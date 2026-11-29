#include "CoreDNSPlan.h"

#include <algorithm>
#include <array>
#include <charconv>
#include <fstream>
#include <map>
#include <set>
#include <stdexcept>
#include <string_view>

#ifdef _WIN32
#include <winsock2.h>
#include <ws2tcpip.h>
#else
#include <arpa/inet.h>
#include <cerrno>
#include <fcntl.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

namespace NovaCoreDNS {
namespace {

using Json = nlohmann::json;
constexpr std::size_t MaximumPlanBytes = 64 * 1024;
constexpr auto ManagedHeader = "# Celestia CoreDNS revision ";

[[noreturn]] void Invalid() { throw std::invalid_argument("Invalid CoreDNS configuration or record."); }

bool IsAlphaNumeric(char value) {
    return (value >= 'A' && value <= 'Z') || (value >= 'a' && value <= 'z') || (value >= '0' && value <= '9');
}

void RequireKeys(const Json& object, std::initializer_list<std::string_view> keys) {
    if (!object.is_object() || std::any_of(object.begin(), object.end(), [](const Json& value) { return value.is_null(); })) Invalid();
    for (auto member = object.begin(); member != object.end(); ++member) {
        if (std::find(keys.begin(), keys.end(), member.key()) == keys.end()) Invalid();
    }
}

std::string ReadFile(const std::filesystem::path& path, std::size_t limit) {
    std::ifstream input(path, std::ios::binary);
    if (!input) throw std::runtime_error("CoreDNS input is unavailable.");
    std::string data(limit + 1, '\0');
    input.read(data.data(), static_cast<std::streamsize>(data.size()));
    if (input.bad() || !input.eof() || input.gcount() == 0) throw std::runtime_error("CoreDNS input exceeds its limit or is empty.");
    data.resize(static_cast<std::size_t>(input.gcount()));
    return data;
}

std::string Domain(std::string name) {
    if (!name.empty() && name.back() == '.') name.pop_back();
    if (name.empty() || name.size() > 253) Invalid();
    auto remaining = std::string_view(name);
    while (!remaining.empty()) {
        const auto separator = remaining.find('.');
        const auto label = remaining.substr(0, separator);
        if (label.empty() || label.size() > 63 || !IsAlphaNumeric(label.front()) || !IsAlphaNumeric(label.back()) ||
            !std::all_of(label.begin(), label.end(), [](char ch) { return IsAlphaNumeric(ch) || ch == '-'; })) Invalid();
        if (separator == std::string_view::npos) break;
        remaining.remove_prefix(separator + 1);
        if (remaining.empty()) Invalid();
    }
    for (char& ch : name) if (ch >= 'A' && ch <= 'Z') ch = static_cast<char>(ch + ('a' - 'A'));
    return name;
}

bool Address(const std::string& value, int family) {
    std::array<unsigned char, 16> bytes{};
    return !value.empty() && value.size() <= 45 && value.find('\0') == std::string::npos &&
        inet_pton(family, value.c_str(), bytes.data()) == 1;
}

std::uint32_t Number(std::string_view text, std::uint32_t maximum) {
    if (text.empty() || text.size() > 10) Invalid();
    std::uint32_t value = 0;
    const auto parsed = std::from_chars(text.data(), text.data() + text.size(), value);
    if (parsed.ec != std::errc{} || parsed.ptr != text.data() + text.size() || value > maximum) Invalid();
    return value;
}

std::uint32_t JsonNumber(const Json& value, std::uint32_t maximum) {
    if (!value.is_number_unsigned() || value.get<std::uint64_t>() > maximum) Invalid();
    return value.get<std::uint32_t>();
}

std::string Quoted(const std::string& value) {
    if (value.empty() || value.size() > 255) Invalid();
    std::string result = "\"";
    for (const unsigned char ch : value) {
        if (ch < 32 || ch >= 127) Invalid();
        if (ch == '"' || ch == '\\') result += '\\';
        result += static_cast<char>(ch);
    }
    return result + '"';
}

std::string RecordValue(const std::string& type, const std::string& value) {
    if (type == "A" || type == "AAAA") {
        if (!Address(value, type == "A" ? AF_INET : AF_INET6)) Invalid();
        return value;
    }
    if (type == "CNAME" || type == "NS") return Domain(value) + '.';
    if (type == "TXT") return Quoted(value);
    const auto first = value.find(' ');
    if (first == std::string::npos) Invalid();
    if (type == "MX") return std::to_string(Number(std::string_view(value).substr(0, first), 65535)) + ' ' +
        Domain(value.substr(first + 1)) + '.';
    if (type == "CAA") {
        const auto second = value.find(' ', first + 1);
        if (second == std::string::npos) Invalid();
        const auto tag = value.substr(first + 1, second - first - 1);
        if (tag != "issue" && tag != "issuewild" && tag != "iodef") Invalid();
        return std::to_string(Number(std::string_view(value).substr(0, first), 255)) + ' ' + tag + ' ' + Quoted(value.substr(second + 1));
    }
    Invalid();
}

Zone ParseZone(const Json& item, std::size_t& total) {
    RequireKeys(item, {"name", "primaryNameServer", "responsibleMailbox", "records"});
    Zone zone;
    zone.name = Domain(item.at("name").get<std::string>());
    zone.primaryNameServer = Domain(item.value("primaryNameServer", "ns." + zone.name));
    zone.responsibleMailbox = Domain(item.value("responsibleMailbox", "hostmaster." + zone.name));
    const auto& records = item.at("records");
    if (!records.is_array() || records.size() > 512 - total) Invalid();
    total += records.size();
    std::map<std::string, bool> ownerAliases;
    std::set<std::string> uniqueRecords;
    for (const auto& record : records) {
        RequireKeys(record, {"name", "type", "value", "ttl"});
        auto owner = record.at("name").get<std::string>();
        if (owner != "@") {
            if (!owner.empty() && owner.back() == '.') Invalid();
            owner = Domain(owner);
            Domain(owner + '.' + zone.name);
        }
        const auto type = record.at("type").get<std::string>();
        const auto value = RecordValue(type, record.at("value").get<std::string>());
        const auto ttl = record.contains("ttl") ? JsonNumber(record.at("ttl"), 604800) : 3600;
        const bool alias = type == "CNAME";
        const auto existing = ownerAliases.emplace(owner, alias);
        if ((alias && (owner == "@" || value == owner + '.' + zone.name + '.')) ||
            (!existing.second && (existing.first->second || alias))) Invalid();
        if (!uniqueRecords.insert(owner + ' ' + type + ' ' + value).second) Invalid();
        zone.records.push_back(owner + ' ' + std::to_string(ttl) + " IN " + type + ' ' + value + '\n');
    }
    return zone;
}

std::string ZoneText(const Zone& zone, std::uint32_t revision) {
    auto text = "$ORIGIN " + zone.name + ".\n$TTL 3600\n@ IN SOA " + zone.primaryNameServer + ". " +
        zone.responsibleMailbox + ". " + std::to_string(revision) + " 3600 600 604800 300\n@ IN NS " + zone.primaryNameServer + ".\n";
    for (const auto& line : zone.records) text += line;
    return text;
}

std::string Corefile(const Plan& plan, const std::string& base, std::uint32_t revision) {
    std::string result = ManagedHeader + std::to_string(revision) + '\n';
    for (const auto& zone : plan.zones) {
        result += zone.name + ':' + std::to_string(plan.port) + " {\n    bind " + plan.bindAddress +
            "\n    errors\n    reload 2s 0s\n    file " + base + "/" + zone.name + ".zone " + zone.name + " {\n        reload 0\n    }\n}\n";
    }
    return result;
}

} // namespace

Plan ReadPlan(const std::filesystem::path& file) {
    try {
        auto spec = Json::parse(ReadFile(file, MaximumPlanBytes), [](int depth, Json::parse_event_t, Json&) {
            if (depth > 6) Invalid();
            return true;
        });
        RequireKeys(spec, {"schema_version", "bindAddress", "listenPort", "zones"});
        if (!spec.at("schema_version").is_number_integer() || spec.at("schema_version") != 1) Invalid();
        const auto bind = spec.at("bindAddress").get<std::string>();
        if (bind != "127.0.0.1" && bind != "::1") Invalid();
        const auto port = JsonNumber(spec.at("listenPort"), 65535);
        if (port < 1024) Invalid();
        const auto& zones = spec.at("zones");
        if (!zones.is_array() || zones.empty() || zones.size() > 32) Invalid();
        std::size_t count = 0;
        std::set<std::string> names;
        std::vector<Zone> parsed;
        for (const auto& item : zones) {
            auto zone = ParseZone(item, count);
            if (!names.insert(zone.name).second) Invalid();
            parsed.push_back(std::move(zone));
        }
        return {std::move(spec), bind, static_cast<std::uint16_t>(port), std::move(parsed)};
    } catch (const Json::exception&) {
        Invalid();
    }
}

std::uint32_t ParseRevision(const std::string& value) { return Number(value, 2147483647); }

Json RenderPlan(const Plan& plan) {
    auto zones = Json::object();
    for (const auto& zone : plan.zones) zones[zone.name + ".zone"] = ZoneText(zone, 1);
    return {{"corefile", Corefile(plan, "./zones", 1)}, {"zones", std::move(zones)}};
}

#ifndef _WIN32
namespace {

class File {
public:
    explicit File(int value) : fd(value) {
        if (fd < 0) throw std::runtime_error("CoreDNS runtime file is unavailable.");
    }
    File(const File&) = delete;
    File& operator=(const File&) = delete;
    ~File() { close(fd); }
    const int fd;
};

void CheckDirectory(const std::filesystem::path& path) {
    struct stat info {};
    if (lstat(path.c_str(), &info) != 0 || !S_ISDIR(info.st_mode) || info.st_uid != geteuid() || (info.st_mode & 0077) != 0) {
        throw std::runtime_error("CoreDNS requires a private, operator-owned runtime directory.");
    }
}

void CheckFile(int fd) {
    struct stat info {};
    if (fstat(fd, &info) != 0 || !S_ISREG(info.st_mode) || info.st_uid != geteuid() ||
        (info.st_mode & 0077) != 0 || info.st_nlink != 1) throw std::runtime_error("Invalid CoreDNS runtime file.");
}

void WriteFile(const std::filesystem::path& path, std::string_view contents) {
    const File file(open(path.c_str(), O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600));
    while (!contents.empty()) {
        const auto size = write(file.fd, contents.data(), contents.size());
        if (size < 0 && errno == EINTR) continue;
        if (size <= 0) throw std::runtime_error("Could not write CoreDNS configuration.");
        contents.remove_prefix(static_cast<std::size_t>(size));
    }
    if (fsync(file.fd) != 0) throw std::runtime_error("Could not synchronize CoreDNS configuration.");
}

void SyncDirectory(const std::filesystem::path& path) {
    const File directory(open(path.c_str(), O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC));
    if (fsync(directory.fd) != 0) throw std::runtime_error("Could not synchronize CoreDNS runtime directory.");
}

class Runtime {
public:
    explicit Runtime(const std::filesystem::path& root) : root_(ValidatedRoot(root)),
        lock_(open((root_ / ".coredns.lock").c_str(), O_RDWR | O_CREAT | O_NOFOLLOW | O_CLOEXEC, 0600)) {
        CheckFile(lock_.fd);
        if (flock(lock_.fd, LOCK_EX | LOCK_NB) != 0) throw std::runtime_error("CoreDNS configuration is being changed.");
        revisions_ = root_ / "revisions";
        if (mkdir(revisions_.c_str(), 0700) != 0 && errno != EEXIST) throw std::runtime_error("Could not create CoreDNS revisions.");
        CheckDirectory(revisions_);
    }

    std::uint32_t Activate(const Plan& plan, std::uint32_t expected) const {
        const auto active = Current();
        if (active != expected) throw std::runtime_error("The active CoreDNS revision has changed.");
        if (active != 0) {
            const auto previous = ReadRevision(active);
            if (previous.bindAddress != plan.bindAddress || previous.port != plan.port) {
                throw std::runtime_error("Use a separate CoreDNS runtime to change its listen address or port.");
            }
        }
        std::uint32_t sequence = 0;
        std::size_t count = 0;
        for (const auto& entry : std::filesystem::directory_iterator(revisions_)) {
            if (++count >= 1024) throw std::runtime_error("CoreDNS revision storage is full.");
            const auto name = entry.path().filename().string();
            if (name.size() < 2 || name.front() != 'r') throw std::runtime_error("Unexpected CoreDNS revision entry.");
            CheckDirectory(entry.path());
            sequence = std::max(sequence, ParseRevision(name.substr(1)));
        }
        if (sequence >= 2147483646) throw std::runtime_error("CoreDNS revision limit reached.");
        const auto revision = sequence + 1;
        const auto folder = RevisionPath(revision);
        if (mkdir(folder.c_str(), 0700) != 0) throw std::runtime_error("Could not create CoreDNS revision.");
        for (const auto& zone : plan.zones) WriteFile(folder / (zone.name + ".zone"), ZoneText(zone, revision));
        WriteFile(folder / "plan.json", plan.specification.dump());
        const auto staged = folder / "Corefile";
        WriteFile(staged, Corefile(plan, folder.string(), revision));
        SyncDirectory(folder);
        SyncDirectory(revisions_);
        if (rename(staged.c_str(), (root_ / "Corefile").c_str()) != 0) throw std::runtime_error("Could not activate CoreDNS configuration.");
        SyncDirectory(root_);
        return revision;
    }

    Plan ReadRevision(std::uint32_t revision) const {
        if (!revision) throw std::runtime_error("CoreDNS revision is required.");
        const auto directory = RevisionPath(revision);
        CheckDirectory(directory);
        const auto path = directory / "plan.json";
        const File file(open(path.c_str(), O_RDONLY | O_NOFOLLOW | O_CLOEXEC));
        CheckFile(file.fd);
        return ReadPlan(path);
    }

private:
    static std::filesystem::path ValidatedRoot(const std::filesystem::path& root) {
        const auto text = root.string();
        if (!root.is_absolute() || text.size() > 512 || root.lexically_normal() != root ||
            !std::all_of(text.begin(), text.end(), [](char ch) { return IsAlphaNumeric(ch) || ch == '/' || ch == '.' || ch == '-' || ch == '_'; })) {
            throw std::runtime_error("An absolute private CoreDNS runtime directory is required.");
        }
        CheckDirectory(root);
        return root;
    }

    std::filesystem::path RevisionPath(std::uint32_t revision) const { return revisions_ / ("r" + std::to_string(revision)); }

    std::uint32_t Current() const {
        const auto path = root_ / "Corefile";
        const int descriptor = open(path.c_str(), O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
        if (descriptor < 0 && errno == ENOENT) return 0;
        const File file(descriptor);
        CheckFile(file.fd);
        const auto content = ReadFile(path, MaximumPlanBytes);
        constexpr auto header = std::string_view(ManagedHeader);
        const auto newline = content.find('\n');
        if (newline == std::string::npos || content.compare(0, header.size(), header) != 0) throw std::runtime_error("Corefile is managed externally.");
        return ParseRevision(content.substr(header.size(), newline - header.size()));
    }

    const std::filesystem::path root_;
    const File lock_;
    std::filesystem::path revisions_;
};

} // namespace
#endif

std::uint32_t Apply(const std::filesystem::path& root, const Plan& plan, std::uint32_t expected) {
#ifdef _WIN32
    throw std::runtime_error("CoreDNS revision activation requires the POSIX runtime.");
#else
    return Runtime(root).Activate(plan, expected);
#endif
}

std::uint32_t Rollback(const std::filesystem::path& root, std::uint32_t revision, std::uint32_t expected) {
#ifdef _WIN32
    throw std::runtime_error("CoreDNS revision activation requires the POSIX runtime.");
#else
    const Runtime runtime(root);
    return runtime.Activate(runtime.ReadRevision(revision), expected);
#endif
}

} // namespace NovaCoreDNS
