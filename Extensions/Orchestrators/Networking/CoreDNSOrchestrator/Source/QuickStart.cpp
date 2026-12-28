#include "CoreDNSPlan.h"
#include <algorithm>
#include <charconv>
#include <fstream>
#include <map>
#include <optional>
#include <sstream>
#include <stdexcept>
#include <string_view>

namespace NovaCoreDNS {
namespace {
using Json = nlohmann::json;

void Require(bool ok) {
    if (!ok) throw std::invalid_argument("Unsupported QuickStart zone. Check owner, TTL, IN records, quoted values, apex SOA and absolute targets.");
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

// Master-file times accept raw seconds or a sequence such as 1w2d3h.
// The SOA serial is a distinct unsigned integer, never a duration.
std::uint32_t Duration(std::string_view text) {
    std::uint64_t total = 0;
    const auto* part = text.data();
    const auto* end = part + text.size();
    do {
        std::uint32_t n = 0;
        const auto parsed = std::from_chars(part, end, n);
        Require(parsed.ec == std::errc{});
        std::uint64_t factor = 1;
        if (parsed.ptr == end) {
            Require(part == text.data());
            part = end;
        } else {
            switch (*parsed.ptr) {
                case 'w': case 'W': factor = 604800; break;
                case 'd': case 'D': factor = 86400; break;
                case 'h': case 'H': factor = 3600; break;
                case 'm': case 'M': factor = 60; break;
                case 's': case 'S': break;
                default: Require(false);
            }
            part = parsed.ptr + 1;
        }
        total += n * factor;
        Require(total <= 2147483647);
    } while (part < end);
    return static_cast<std::uint32_t>(total);
}

struct Record {
    bool inheritOwner = false;
    std::vector<std::string> fields;
};

// Each parenthesized group belongs to one record. Quoted punctuation
// and comments never affect grouping. No directives open other files.
bool NextRecord(std::istream& source, Record& record) {
    auto& fields = record.fields;
    fields.clear();
    bool grouped = false, open = false;
    for (std::string line; std::getline(source, line);) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        Require(line.find_first_of("\r\v\f") == std::string::npos);
        if (fields.empty()) record.inheritOwner = line.find_first_of(" \t") == 0;
        for (size_t pos = 0; pos < line.size();) {
            const char ch = line[pos++];
            if (ch == ';') break;
            if (ch == ' ' || ch == '\t') continue;
            if (ch == '(') {
                Require(!grouped && !fields.empty());
                grouped = open = true;
                continue;
            }
            if (ch == ')') {
                Require(open);
                open = false;
                continue;
            }
            Require(fields.size() < 128);
            std::string field(1, ch);
            if (ch == '"') {
                // Keep the opening quote as the type marker for TXT and CAA.
                while (pos < line.size() && line[pos] != '"') {
                    if (line[pos] == '\\') {
                        ++pos;
                        Require(pos < line.size() && (line[pos] == '\\' || line[pos] == '"'));
                    }
                    field += line[pos++];
                }
                Require(pos < line.size());
                ++pos;
                Require(pos == line.size() || std::string_view(" \t();").find(line[pos]) != std::string_view::npos);
            } else {
                const auto stop = line.find_first_of(" \t();", pos);
                field += line.substr(pos, stop - pos);
                Require(field.find_first_of("\\\"") == std::string::npos);
                pos = stop;
            }
            fields.emplace_back(std::move(field));
        }
        if (!open && !fields.empty()) return true;
    }
    Require(!open);
    return false;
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
    Record record;
    std::string owner;
    Json normalizedText = Json::array();
    while (NextRecord(lines, record)) {
        const auto& f = record.fields;
        if (f[0][0] == '$') {
            Require(f.size() == 2);
            const auto directive = Canonical(f[0]);
            if (directive == "$ttl") fallback = Duration(f[1]);
            else Require(directive == "$origin" && Canonical(f[1]) == origin + ".");
            continue;
        }
        size_t pos = 0;
        if (!record.inheritOwner) {
            owner = Canonical(f[pos++]);
            if (owner == origin + ".") owner = "@";
            else if (owner.back() == '.') {
                Require(owner.size() > suffix.size() && owner.compare(owner.size()-suffix.size(), suffix.size(), suffix) == 0);
                owner.resize(owner.size()-suffix.size());
            }
        }
        Require(!owner.empty());
        auto lifetime = fallback;
        bool explicitTTL = false, explicitClass = false;
        while (pos < f.size()) {
            if (Canonical(f[pos]) == "in") {
                Require(!explicitClass);
                explicitClass = true;
            } else if (f[pos][0] >= '0' && f[pos][0] <= '9') {
                Require(!explicitTTL);
                explicitTTL = true;
                lifetime = Duration(f[pos]);
            } else break;
            ++pos;
        }
        Require(lifetime && pos + 1 < f.size());
        auto type = f[pos];
        for (auto& ch : type) if (ch >= 'a' && ch <= 'z') ch -= 'a' - 'A';
        const size_t r = pos+1;
        if (type == "SOA") {
            Require(!serial && owner == "@" && f.size() == r+7 && f[r].back() == '.' && f[r+1].back() == '.');
            zone["primaryNameServer"] = Canonical(f[r]);
            zone["responsibleMailbox"] = Canonical(f[r+1]);
            serial = Number(f[r+2]);
            zone["refresh"] = Duration(f[r+3]);
            zone["retry"] = Duration(f[r+4]);
            zone["expire"] = Duration(f[r+5]);
            zone["minimum"] = Duration(f[r+6]);
            continue;
        }
        Require(serial.has_value() && zone["records"].size() < 4096);
        const auto set = owner + " " + type;
        auto& current = ttl.emplace(set, *lifetime).first->second;
        if (current != *lifetime) {
            current = std::min(current, *lifetime);
            changes.push_back(set);
        }
        if (type == "NS" && owner == "@" && f.size() == r+1 && Canonical(f[r]) == zone.at("primaryNameServer")) {
            Require(!primarySeen);
            primarySeen = true;
            continue;
        }
        std::string value;
        if (type == "TXT") {
            bool regroup = false;
            for (size_t i = r; i < f.size(); ++i) {
                Require(f[i].front() == '"' && f[i].size() <= 256);
                if (f[i].size() == 1 || (i+1 < f.size() && f[i].size() != 256)) regroup = true;
                value += f[i].substr(1);
                Require(value.size() <= 4096);
            }
            if (regroup) normalizedText.push_back(set);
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
            {"normalizedTXT", normalizedText}, {"specification", plan.specification}};
}
} // namespace NovaCoreDNS
