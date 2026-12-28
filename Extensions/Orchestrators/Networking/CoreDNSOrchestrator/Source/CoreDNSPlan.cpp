#include "CoreDNSPlan.h"

#include <algorithm>
#include <array>
#include <charconv>
#include <fstream>
#include <map>
#include <set>
#include <sstream>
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
constexpr std::size_t MaximumPlanBytes = 1024 * 1024;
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

std::string Domain(std::string name, bool owner = false) {
    if (!name.empty() && name.back() == '.') name.pop_back();
    if (name.empty() || name.size() > 253) Invalid();
    auto remaining = std::string_view(name);
    while (!remaining.empty()) {
        const auto separator = remaining.find('.');
        const auto label = remaining.substr(0, separator);
        const bool wildcard = owner && remaining.size() == name.size() && label == "*";
        if (!wildcard && (label.empty() || label.size() > 63 || label.front() == '-' || label.back() == '-' ||
            !std::all_of(label.begin(), label.end(), [owner](char ch) {
                return IsAlphaNumeric(ch) || ch == '-' || (owner && ch == '_');
            }))) Invalid();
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
    if (type == "CNAME" || type == "NS" || type == "PTR" || type == "DNAME") return Domain(value) + '.';
    if (type == "TXT") {
        if (value.empty() || value.size() > 4096) Invalid();
        std::string result;
        for (std::size_t offset = 0; offset < value.size(); offset += 255) {
            if (offset) result += ' ';
            result += Quoted(value.substr(offset, 255));
        }
        return result;
    }
    if (type == "MX" && value == "0 .") return value;
    if (type == "SRV" || type == "TLSA" || type == "DS" || type == "SSHFP") {
        if (value.find_first_of("\t\r\n\v\f") != std::string::npos) Invalid();
        std::istringstream input(value);
        std::string a, b, c, data, extra;
        if (!(input >> a >> b) || (type != "SSHFP" && !(input >> c)) || !(input >> data) || input >> extra) Invalid();
        if (type == "SRV") {
            return std::to_string(Number(a, 65535)) + ' ' + std::to_string(Number(b, 65535)) + ' ' +
                std::to_string(Number(c, 65535)) + ' ' + (data == "." ? "." : Domain(data) + '.');
        }
        if (data.size() > 8192 || data.size() % 2 || data.find_first_not_of("0123456789abcdefABCDEF") != std::string::npos) Invalid();
        const auto first = Number(a, type == "DS" ? 65535 : type == "TLSA" ? 3 : 255);
        const auto second = Number(b, type == "TLSA" ? 1 : 255);
        const auto digest = type == "SSHFP" ? second : Number(c, type == "TLSA" ? 2 : 255);
        if (type == "TLSA" && ((digest == 1 && data.size() != 64) || (digest == 2 && data.size() != 128))) Invalid();
        if (type != "TLSA" && ((digest == 1 && data.size() != 40) || (digest == 2 && data.size() != 64) ||
            (type == "DS" && digest == 4 && data.size() != 96))) Invalid();
        return std::to_string(first) + ' ' + std::to_string(second) + ' ' +
            (type == "SSHFP" ? "" : std::to_string(digest) + ' ') + data;
    }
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
    RequireKeys(item, {"name", "primaryNameServer", "responsibleMailbox", "records", "ttl", "refresh", "retry", "expire", "minimum"});
    Zone zone;
    zone.name = Domain(item.at("name").get<std::string>());
    zone.primaryNameServer = Domain(item.value("primaryNameServer", "ns." + zone.name));
    zone.responsibleMailbox = Domain(item.value("responsibleMailbox", "hostmaster." + zone.name));
    const auto setting = [&](const char* key, std::uint32_t fallback) {
        return item.contains(key) ? JsonNumber(item.at(key), 2147483647) : fallback;
    };
    zone.ttl = setting("ttl", 3600);
    zone.refresh = setting("refresh", 3600);
    zone.retry = setting("retry", 600);
    zone.expire = setting("expire", 604800);
    zone.minimum = setting("minimum", 300);
    if (!zone.refresh || !zone.retry || zone.expire <= zone.refresh) Invalid();
    const auto& records = item.at("records");
    if (!records.is_array() || records.size() > 4096 - total) Invalid();
    total += records.size();
    std::map<std::string, bool> ownerAliases;
    std::set<std::string> uniqueRecords{"@ NS " + zone.primaryNameServer + "."};
    std::map<std::string, std::uint32_t> rrsetTtl{{"@ NS", zone.ttl}};
    for (const auto& record : records) {
        RequireKeys(record, {"name", "type", "value", "ttl"});
        auto owner = record.at("name").get<std::string>();
        if (owner != "@") {
            if (!owner.empty() && owner.back() == '.') Invalid();
            owner = Domain(owner, true);
            Domain(owner + '.' + zone.name, true);
        }
        const auto type = record.at("type").get<std::string>();
        const auto value = RecordValue(type, record.at("value").get<std::string>());
        const auto ttl = record.contains("ttl") ? JsonNumber(record.at("ttl"), 2147483647) : zone.ttl;
        if (rrsetTtl.emplace(owner + ' ' + type, ttl).first->second != ttl) Invalid();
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
    auto text = "$ORIGIN " + zone.name + ".\n$TTL " + std::to_string(zone.ttl) + "\n@ IN SOA " + zone.primaryNameServer + ". " +
        zone.responsibleMailbox + ". " + std::to_string(revision) + " " + std::to_string(zone.refresh) + " " +
        std::to_string(zone.retry) + " " + std::to_string(zone.expire) + " " + std::to_string(zone.minimum) + "\n@ IN NS " + zone.primaryNameServer + ".\n";
    for (const auto& line : zone.records) text += line;
    return text;
}

std::string Corefile(const Plan& plan, const std::string& base, std::uint32_t revision) {
    std::string result = ManagedHeader + std::to_string(revision) + '\n';
    // Keep the reload loop alive when the last zone is removed.
    if (plan.zones.empty()) {
        return result + ".:" + std::to_string(plan.port) + " {\n    bind " + plan.bindAddress +
            "\n    errors\n    reload 2s 0s\n    template ANY ANY {\n        rcode REFUSED\n    }\n}\n";
    }
    for (const auto& zone : plan.zones) {
        result += zone.name + ':' + std::to_string(plan.port) + " {\n    bind " + plan.bindAddress +
            "\n    errors\n    reload 2s 0s\n    file " + base + "/" + zone.name + ".zone " + zone.name + " {\n        reload 0\n    }\n}\n";
    }
    return result;
}

} // namespace

static Plan ParsePlan(const std::string& contents) {
    try {
        auto spec = Json::parse(contents, [](int depth, Json::parse_event_t, Json&) {
            if (depth > 6) Invalid();
            return true;
        });
        RequireKeys(spec, {"schema_version", "bindAddress", "listenPort", "zones", "exposure"});
        if (!spec.at("schema_version").is_number_integer() || spec.at("schema_version") != 1) Invalid();
        const auto bind = spec.at("bindAddress").get<std::string>();
        const auto exposure = spec.value("exposure", "loopback");
        if (exposure == "loopback") {
            if (bind != "127.0.0.1" && bind != "::1") Invalid();
        } else if (exposure != "authoritative" || (!Address(bind, AF_INET) && !Address(bind, AF_INET6))) Invalid();
        const auto port = JsonNumber(spec.at("listenPort"), 65535);
        if (port < 1024 && !(port == 53 && exposure == "authoritative")) Invalid();
        const auto& zones = spec.at("zones");
        if (!zones.is_array() || zones.size() > 32) Invalid();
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

Plan ReadPlan(const std::filesystem::path& file) {
    return ParsePlan(ReadFile(file, MaximumPlanBytes));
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

public:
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

private:
    const std::filesystem::path root_;
    const File lock_;
    std::filesystem::path revisions_;
};

} // namespace

Json Show(const std::filesystem::path& root, const std::string& revision, bool render) {
    const Runtime runtime(root);
    const auto active = runtime.Current();
    const auto selected = revision == "active" ? active : ParseRevision(revision);
    const auto plan = runtime.ReadRevision(selected);
    if (render) {
        auto zones = Json::object();
        for (const auto& zone : plan.zones) zones[zone.name + ".zone"] = ZoneText(zone, selected);
        return {{"revision", selected}, {"corefile", Corefile(plan, "./zones", selected)}, {"zones", std::move(zones)}};
    }
    return {{"revision", selected}, {"active", active}, {"specification", plan.specification}};
}

std::uint32_t Change(const std::filesystem::path& root, const std::filesystem::path& file, std::uint32_t expected) {
    try {
        const auto patch = Json::parse(ReadFile(file, MaximumPlanBytes), [](int depth, Json::parse_event_t, Json&) {
            if (depth > 8) Invalid();
            return true;
        });
        if (!patch.is_array() || patch.empty() || patch.size() > 512) Invalid();
        for (const auto& operation : patch) {
            RequireKeys(operation, {"op", "path", "value"});
            const auto path = operation.at("path").get<std::string>();
            const auto op = operation.at("op").get<std::string>();
            if (path.rfind("/zones/", 0) != 0 || path.size() > 128 ||
                (op != "add" && op != "remove" && op != "replace" && op != "test") ||
                (op == "remove") == operation.contains("value")) Invalid();
        }
        const Runtime runtime(root);
        if (runtime.Current() != expected) throw std::runtime_error("The active CoreDNS revision has changed.");
        const auto changed = runtime.ReadRevision(expected).specification.patch(patch).dump();
        if (changed.size() > MaximumPlanBytes) Invalid();
        return runtime.Activate(ParsePlan(changed), expected);
    } catch (const Json::exception&) {
        throw std::invalid_argument("Invalid DNS change or failed precondition.");
    }
}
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
