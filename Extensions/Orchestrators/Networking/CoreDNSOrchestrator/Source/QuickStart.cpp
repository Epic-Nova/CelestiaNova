#include "CoreDNSPlan.h"
#include <algorithm>
#include <charconv>
#include <fstream>
#include <map>
#include <optional>
#include <sstream>
#include <stdexcept>

namespace NovaCoreDNS {
namespace {
using Json = nlohmann::json;

void Require(bool ok) {
    if (!ok) throw std::invalid_argument("Unsupported QuickStart zone. Use explicit IN records, a single SOA and absolute targets.");
}

std::string Canonical(std::string value) {
    for (auto& ch : value) if (ch >= 'A' && ch <= 'Z') ch += 'a' - 'A';
    return value;
}

std::uint32_t Number(const std::string& value) {
    std::uint32_t n = 0;
    const auto parsed = std::from_chars(value.data(), value.data()+value.size(), n);
    Require(parsed.ec == std::errc{} && parsed.ptr == value.data()+value.size());
    return n;
}

// This is the single-line QuickStart format. Never execute directives or
// follow includes, and reject records that cannot be represented losslessly.
std::vector<std::string> Fields(const std::string& line) {
    std::vector<std::string> result;
    std::istringstream input(line);
    while (input >> std::ws && input.peek() != EOF && input.peek() != ';') {
        std::string token;
        if (input.peek() == '"') {
            input.get();
            char ch;
            while (input.get(ch) && ch != '"') {
                if (ch == '\\') Require(input.get(ch) && (ch == '\\' || ch == '"'));
                token += ch;
            }
            Require(input.good() && (input.peek() == EOF || input.peek() == ';' ||
                    std::isspace(static_cast<unsigned char>(input.peek()))));
            token = '"' + token;
        } else {
            while (input.peek() != EOF && input.peek() != ';' && !std::isspace(static_cast<unsigned char>(input.peek()))) {
                const auto ch = static_cast<char>(input.get());
                Require(ch != '\\' && ch != '(' && ch != ')' && ch != '"');
                token += ch;
            }
        }
        Require(!token.empty() && result.size() < 32);
        result.emplace_back(std::move(token));
    }
    return result;
}
}

Json ImportQuickStart(const std::filesystem::path& file, std::string origin) {
    origin = Canonical(origin);
    if (!origin.empty() && origin.back() == '.') origin.pop_back();
    Require(!origin.empty() && origin.size() <= 253);
    std::ifstream source(file, std::ios::binary);
    std::string bytes(1024 * 1024 + 1, '\0');
    source.read(bytes.data(), bytes.size());
    Require(!source.bad() && source.eof() && source.gcount() > 0);
    bytes.resize(source.gcount());
    Require(bytes.find('\0') == std::string::npos);
    std::istringstream lines(bytes);
    Json zone{{"name", origin}, {"records", Json::array()}};
    std::map<std::string, std::uint32_t> ttl;
    std::optional<std::uint32_t> fallback, serial;
    const auto suffix = "." + origin + ".";
    Json changes = Json::array();
    bool primarySeen = false;
    for (std::string line; std::getline(lines, line);) {
        const auto f = Fields(line);
        if (f.empty()) continue;
        if (f[0] == "$ORIGIN") { Require(f.size() == 2 && Canonical(f[1]) == origin + "."); continue; }
        if (f[0] == "$TTL") { Require(f.size() == 2); fallback = Number(f[1]); continue; }
        Require(f.size() >= 4 && f[0][0] != '$');
        auto owner = Canonical(f[0]);
        if (owner == origin + ".") owner = "@";
        else if (owner.back() == '.') {
            Require(owner.size() > suffix.size() && owner.compare(owner.size()-suffix.size(), suffix.size(), suffix) == 0);
            owner.resize(owner.size()-suffix.size());
        }
        const size_t pos = f[1] == "IN" ? 1 : 2;
        Require(f.size() > pos + 2 && f[pos] == "IN" && (pos == 2 || fallback));
        const auto lifetime = pos == 2 ? Number(f[1]) : *fallback;
        Require(lifetime <= 2147483647);
        const auto& type = f[pos+1];
        const size_t r = pos+2;
        if (type == "SOA") {
            Require(!serial && owner == "@" && f.size() == r+7 && f[r].back() == '.' && f[r+1].back() == '.');
            zone["primaryNameServer"] = Canonical(f[r]);
            zone["responsibleMailbox"] = Canonical(f[r+1]);
            serial = Number(f[r+2]);
            zone["refresh"] = Number(f[r+3]);
            zone["retry"] = Number(f[r+4]);
            zone["expire"] = Number(f[r+5]);
            zone["minimum"] = Number(f[r+6]);
            continue;
        }
        Require(serial.has_value() && zone["records"].size() < 4096);
        const auto set = owner + " " + type;
        auto& current = ttl.emplace(set, lifetime).first->second;
        if (current != lifetime) {
            current = std::min(current, lifetime);
            changes.push_back(set);
        }
        if (type == "NS" && owner == "@" && f.size() == r+1 && Canonical(f[r]) == zone.at("primaryNameServer")) {
            Require(!primarySeen);
            primarySeen = true;
            continue;
        }
        std::string value;
        if (type == "TXT") {
            for (size_t i = r; i < f.size(); ++i) {
                Require(f[i].front() == '"' && f[i].size() <= 256 && (i+1 == f.size() || f[i].size() == 256));
                value += f[i].substr(1);
            }
        } else {
            if (type == "NS" || type == "CNAME" || type == "PTR" || type == "DNAME" ||
                type == "MX" || type == "SRV") Require(f.back().back() == '.');
            for (size_t i = r; i < f.size(); ++i) {
                if (i > r) value += ' ';
                if (f[i].front() == '"') {
                    Require(type == "CAA" && i == r+2 && i+1 == f.size());
                    value += f[i].substr(1);
                } else value += f[i];
            }
        }
        zone["records"].push_back({{"name", owner}, {"type", type}, {"value", value}});
    }
    Require(serial.has_value() && primarySeen);
    zone["ttl"] = ttl.at("@ NS");
    for (auto& rr : zone.at("records"))
        rr["ttl"] = ttl.at(rr.at("name").get<std::string>() + " " + rr.at("type").get<std::string>());
    const Json spec{{"schema_version", 1}, {"bindAddress", "127.0.0.1"}, {"listenPort", 10553},
                    {"zones", Json::array({zone})}};
    auto plan = ParsePlan(spec.dump());
    return {{"status", "preview"}, {"sourceSerial", *serial}, {"normalizedTTL", changes},
            {"specification", plan.specification}};
}
} // namespace NovaCoreDNS
