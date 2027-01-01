#pragma once

#include <algorithm>
#include <array>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <string_view>
#include <set>
#include <stdexcept>
#include <string>
#include <vector>
#include "json.hpp"

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <sddl.h>
#include <aclapi.h>
#else
#include "Utils/PrivateDirectory.h"
#endif

namespace CanvasCore::Client::OwnerPlan {

namespace fs = std::filesystem;
using Json = nlohmann::json;

struct Field {
    const char* key;
    const char* label;
    const char* hint;
};

inline constexpr std::array<Field, 7> Fields{{
    {"repository", "Repository", "GitHub .git or /tree/branch/folder"},
    {"ref", "Commit", "40 lowercase hex digits"},
    {"context", "Build context", ". or a project directory"},
    {"dockerfile", "Dockerfile", "Dockerfile or the preset recipe"},
    {"env_file", "Environment file", "env/service.env"},
    {"domain", "Domain", "app.example.test"},
    {"port", "Container port", "8080"}
}};

inline void Check(bool success) {
    if (!success) throw std::invalid_argument("Invalid owner plan.");
}

inline const std::array<std::string, 5> Depths{"auto", "minimal", "normal", "intermediate", "advanced"};

inline std::string DepthLabel(std::string depth) {
    Check(std::find(Depths.begin(), Depths.end(), depth) != Depths.end());
    depth[0] += 'A' - 'a';
    return depth;
}

namespace Import { inline std::string ReadSource(const fs::path& source); }

// Use the same shipped rules and service presets as the Node validator.
// No path, requirement or default comes from the user's imported file.
inline const Json& ProfileRules() {
    static const auto rules = [] {
        const auto root = fs::current_path() / "Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot";
        auto result = Json::parse(Import::ReadSource(root / "scripts/owner-profiles.json"));
        const auto example = Json::parse(Import::ReadSource(root / "examples/ubuntu22-owner.infraboot"));
        for (const auto& node : example.at("nodes"))
            if (node.contains("source")) result["presets"][node.at("id").get<std::string>()] = node.at("source");
        return result;
    }();
    return rules;
}

struct Service {
    std::string id;
    std::size_t node;
    bool enabled;
    std::array<std::string, Fields.size()> values;
    bool source = true;
    std::string depth = "auto";
    std::string keyPolicy;
    std::string install;
    std::string target;
    bool containerSettings = false;
    std::string cpuShares;
    std::string restart;

    bool Laravel() const {
        return source && ((id == "auth-api" && values[3] == "@celestia/auth") ||
            ((id == "novaverse" || id == "portfolio-api" || id == "everything-gorgeous-api") &&
             values[3] == "@celestia/laravel"));
    }

    std::string KeyReference() const { return "keyforge://" + id + "/APP_KEY"; }

    Json Profile() const {
        const auto& rules = ProfileRules();
        auto profile = rules.at("depths").at(depth);
        if (containerSettings) profile["runtime"] = rules.at("containers").at(depth);
        const auto& services = rules.at("services");
        if (services.contains(id) && services.at(id).contains(depth)) {
            const auto& extra = services.at(id).at(depth);
            if (extra.contains("defaults")) profile["defaults"] = extra.at("defaults");
            if (extra.contains("runtime")) profile.at("runtime").update(extra.at("runtime"));
            if (extra.contains("required")) for (const auto& k : extra.at("required")) profile["required"].push_back(k);
        }
        return profile;
    }

    bool Required(const std::string& field) const {
        const auto required = Profile().at("required");
        return std::find(required.begin(),required.end(),field) != required.end();
    }

    Json Runtime() const {
        Json runtime = Json::object();
        if (!cpuShares.empty()) {
            Check(containerSettings && cpuShares.size() <= 4 && cpuShares.front() != '0' &&
                  cpuShares.find_first_not_of("0123456789") == cpuShares.npos);
            const int shares = std::stoi(cpuShares);
            Check(shares >= 128 && shares <= 8192);
            runtime["cpu_shares"] = shares;
        }
        if (!restart.empty()) {
            Check(containerSettings && (restart == "unless-stopped" || restart == "always"));
            runtime["restart"] = restart;
        }
        return runtime;
    }

    std::string Default(std::string_view key) const {
        if (!source) return {};
        const auto& presets = ProfileRules().at("presets");
        if (!presets.contains(id)) return {};
        const auto& preset = presets.at(id);
        const auto profile = Profile();
        const auto includes = [&](const Json& list) { return std::find(list.begin(),list.end(),key) != list.end(); };
        if (!includes(profile.at("defaults")) || includes(profile.at("required")) ||
            (key == "port" && values[3] != preset.at("dockerfile"))) return {};
        return preset.at(std::string(key)).get<std::string>();
    }

    void FillDefaults() {
        for (std::size_t n = 0; n < values.size(); ++n)
            if (values[n].empty()) values[n] = Default(Fields[n].key);
    }

    std::string Missing() const {
        if (!enabled) return {};
        std::string missing;
        if (containerSettings) {
            if (cpuShares.empty() && Required("cpu_shares")) missing = "CPU shares";
            if (restart.empty() && Required("restart")) missing += missing.empty() ? "Restart policy" : ", Restart policy";
        }
        if (!source) return missing;
        for (std::size_t i = 0; i < values.size(); ++i)
            if (values[i].empty() && Default(Fields[i].key).empty())
                missing += (missing.empty() ? "" : ", ") + std::string(Fields[i].label);
        if (Laravel() && keyPolicy.empty() && Required("app_key_ref"))
            missing += missing.empty() ? "APP_KEY (KeyForge)" : ", APP_KEY (KeyForge)";
        return missing;
    }
};

// Only references belong in a plan. The editor never opens an environment
// file. Full repository, topology and deployment validation stays in control.mjs.
inline void CheckField(const std::string& key, const std::string& value) {
    if (value.empty()) return;
    Check(value.size() <= 256 && std::all_of(value.begin(), value.end(),
          [](unsigned char ch) { return ch >= 32 && ch <= 126; }));
    if (key == "env_file") {
        Check(value.size() > 8 && value.rfind("env/", 0) == 0 &&
              value.compare(value.size() - 4, 4, ".env") == 0 &&
              value.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._/") == value.npos &&
              value.find("/.") == value.npos && value.find("//") == value.npos);
    }
    if (key == "repository") {
        const auto offset = value.rfind("git@github.com:", 0) == 0 ? 15u : 0u;
        Check((offset || value.rfind("https://github.com/", 0) == 0) &&
              value.find_first_of("@?#", offset) == value.npos);
    }
}

// Canonicalize pasted display URLs only on an explicit Save. Full validation
// still runs against the locally trusted owner catalog, including Git pins.
inline std::string CanonicalField(std::string_view key, std::string value) {
    if (value.empty()) return value;
    if (key == "repository" || key == "domain" || key == "ref") {
        value.erase(0, value.find_first_not_of(' '));
        value.erase(value.find_last_not_of(' ') + 1);
    }
    if (key == "domain" || key == "ref") {
        for (char& ch : value) if (ch >= 'A' && ch <= 'Z') ch += 'a' - 'A';
    }
    if (key == "domain") {
        auto host = value;
        if (host.rfind("https://", 0) == 0) host.erase(0, 8);
        if (!host.empty() && host.back() == '/') host.pop_back();
        if (!host.empty() && host.back() == '.') host.pop_back();
        if (!host.empty() && host.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789-.") == host.npos)
            return host;
    }
    if (key == "repository") {
        const auto start = value.rfind("https://github.com/", 0) == 0 ? 19u :
                           value.rfind("git@github.com:", 0) == 0 ? 15u : 0u;
        if (start) {
            if (value.back() == '/') value.pop_back();
            const auto slash = value.find('/', start);
            if (slash != value.npos && slash > start && slash + 1 < value.size() &&
                value.find('/', slash + 1) == value.npos &&
                value.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._/", start) == value.npos &&
                value.compare(value.size() - 4, 4, ".git") != 0) value += ".git";
        }
    }
    return value;
}

inline Service ReadService(const Json& node, std::size_t index, bool owner = true) {
    Service service{node.at("id").get<std::string>(), index, true, {}};
    service.install = node.at("install").get<std::string>();
    service.target = node.at("target").get<std::string>();
    service.containerSettings = owner && service.install == "container";
    if (node.contains("runtime")) {
        const auto& runtime = node.at("runtime");
        Check(service.containerSettings && runtime.is_object());
        if (runtime.contains("cpu_shares")) {
            Check(runtime.at("cpu_shares").is_number_integer());
            service.cpuShares = runtime.at("cpu_shares").dump();
        }
        service.restart = runtime.value("restart", "");
        Check(service.Runtime() == runtime);
    }
    service.depth = node.value("configuration_depth", "auto");
    DepthLabel(service.depth);
    service.source = node.contains("source");
    if (service.source) {
        const auto& source = node.at("source");
        Check(source.is_object() && source.size() == Fields.size() + 1);
        service.enabled = source.at("enabled").get<bool>();
        for (std::size_t n = 0; n < Fields.size(); ++n) {
            service.values[n] = source.at(Fields[n].key).get<std::string>();
            CheckField(Fields[n].key, service.values[n]);
        }
        service.FillDefaults();
    }
    if (node.contains("app_key_ref") || node.contains("app_key_policy")) {
        Check(service.Laravel() && node.at("app_key_ref") == service.KeyReference());
        service.keyPolicy = node.value("app_key_policy", "existing");
        Check(service.keyPolicy == "existing" || service.keyPolicy == "create");
    }
    return service;
}

inline constexpr std::size_t Limit = 262144;

class Draft {
public:
    std::vector<Service> services;

    explicit Draft(const fs::path& file, bool local = false)
        : path_(file), original_(Read()), document_(Parse(original_, services, local)) {}

    static void ValidateImport(const std::string& bytes) {
        std::vector<Service> entries;
        Parse(bytes, entries);
    }

private:
    static Json Parse(const std::string& bytes, std::vector<Service>& services, bool local = false) {
        Check(!bytes.empty() && bytes.size() <= Limit && bytes.find('\0') == bytes.npos);
        std::vector<std::set<std::string>> keys;
        const auto document = Json::parse(bytes, [&](int depth, Json::parse_event_t event, Json& item) {
            Check(depth <= 16);
            if (event == Json::parse_event_t::object_start) keys.emplace_back();
            if (event == Json::parse_event_t::key) Check(keys.back().insert(item.get<std::string>()).second);
            if (event == Json::parse_event_t::object_end) keys.pop_back();
            return true;
        });
        Check(document.is_object() && document.size() == (document.contains("owner_email") ? 5u : 4u) &&
              document.at("version").is_number_integer() && document.at("version") == 2);
        if (document.contains("owner_email")) {
            Check(!local);
            const auto email = document.at("owner_email").get<std::string>();
            Check(email.size() <= 254 && std::count(email.begin(), email.end(), '@') == 1 &&
                  email.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._+-@") == email.npos);
        }
        const auto& catalog = document.at("catalog");
        Check(catalog.is_object() && catalog.size() == 2 && catalog.at("base_url") == (local ? "https://localhost:8443" : "https://owner.invalid"));
        const auto pin = catalog.at("fingerprint").get<std::string>();
        Check(pin.size() == 64 && pin.find_first_not_of("0123456789abcdef") == pin.npos);
        const auto& nodes = document.at("nodes");
        Check(nodes.is_array() && nodes.size() <= 128);
        std::set<std::string> ids;
        for (std::size_t i = 0; i < nodes.size(); ++i) {
            const auto& node = nodes.at(i);
            const auto extras = local ? node.count("credential_ref") + node.count("configuration")
                                      : node.count("source") + node.count("app_key_ref") + node.count("app_key_policy") + node.count("runtime");
            Check(node.is_object() && node.size() == 3u + extras + node.count("configuration_depth") &&
                  (node.at("install") == "container" || node.at("install") == "native") &&
                  (local || node.at("target") == "10.77.240.1"));
            const auto id = node.at("id").get<std::string>();
            Check(!id.empty() && id.size() <= 48 && ids.insert(id).second &&
                  id.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789-") == id.npos);
            services.push_back(ReadService(node, i, !local));
        }
        Check(!services.empty() && (local || std::any_of(services.begin(), services.end(),
              [](const auto& service) { return service.source; })));
        // Keep the original application navigation order, followed by infrastructure.
        std::stable_partition(services.begin(), services.end(), [](const auto& service) { return service.source; });
        const auto& edges = document.at("edges");
        Check(edges.is_array() && edges.size() <= 1024);
        std::set<std::pair<std::string, std::string>> links;
        for (const auto& edge : edges) {
            Check(edge.is_object() && edge.size() == 2);
            const auto from = edge.at("from").get<std::string>();
            const auto to = edge.at("to").get<std::string>();
            Check(from != to && ids.count(from) && ids.count(to) && links.emplace(from, to).second);
        }
        return document;
    }

public:
    std::size_t Incomplete() const {
        return std::count_if(services.begin(), services.end(), [](const auto& entry) {
            return !entry.Missing().empty();
        });
    }

    bool Save() {
        auto normalized = services;
        bool changed = false;
        for (auto& entry : normalized) {
            auto& node = document_.at("nodes").at(entry.node);
            DepthLabel(entry.depth);
            if (entry.depth != "auto" || node.contains("configuration_depth")) node["configuration_depth"] = entry.depth;
            if (entry.containerSettings) {
                const auto runtime = entry.Runtime();
                if (runtime.empty()) node.erase("runtime");
                else node["runtime"] = runtime;
            }
            if (!entry.source) continue;
            entry.FillDefaults();
            if (entry.keyPolicy.empty()) {
                node.erase("app_key_ref");
                node.erase("app_key_policy");
            } else {
                Check(entry.Laravel() && (entry.keyPolicy == "existing" || entry.keyPolicy == "create"));
                node["app_key_ref"] = entry.KeyReference();
                node["app_key_policy"] = entry.keyPolicy;
            }
            auto& target = node.at("source");
            target.at("enabled") = entry.enabled;
            for (std::size_t n = 0; n < Fields.size(); ++n) {
                auto value = CanonicalField(Fields[n].key, entry.values[n]);
                CheckField(Fields[n].key, value);
                changed |= (entry.values[n] != value);
                entry.values[n] = value;
                target.at(Fields[n].key) = value;
            }
        }
        const auto bytes = document_.dump(2) + "\n";
        Check(bytes.size() <= Limit);
#ifndef _WIN32
        Core::PrivateDirectory::Lock lock(path_.parent_path());
        Check(Read() == original_);
        Core::PrivateDirectory::Write(path_, bytes);
#else
        const auto temporary = path_.wstring() + L".draft";
        PSECURITY_DESCRIPTOR security = nullptr;
        Check(ConvertStringSecurityDescriptorToSecurityDescriptorW(
              L"D:P(A;;FA;;;OW)", SDDL_REVISION_1, &security, nullptr));
        SECURITY_ATTRIBUTES attributes{sizeof(SECURITY_ATTRIBUTES), security, FALSE};
        const auto file = CreateFileW(temporary.c_str(), GENERIC_WRITE, 0, &attributes, CREATE_NEW,
                                      FILE_ATTRIBUTE_NORMAL | FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
        LocalFree(security);
        Check(file != INVALID_HANDLE_VALUE);
        DWORD written = 0;
        const bool ok = WriteFile(file, bytes.data(), static_cast<DWORD>(bytes.size()), &written, nullptr)
                     && written == bytes.size() && FlushFileBuffers(file);
        const bool closed = CloseHandle(file);
        try {
            Check(ok && closed && Read() == original_);
            Check(MoveFileExW(temporary.c_str(), path_.c_str(), MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH));
        } catch (...) {
            DeleteFileW(temporary.c_str());
            throw;
        }
#endif
        original_ = bytes;
        for (std::size_t n = 0; n < services.size(); ++n)
            services[n].values = std::move(normalized[n].values);
        return changed;
    }

private:
    fs::path path_;
    std::string original_;
    Json document_;

    std::string Read() const {
        Check(path_.is_absolute() && path_.extension() == ".infraboot" &&
              path_ == path_.lexically_normal() && fs::canonical(path_) == path_ &&
              fs::is_regular_file(fs::symlink_status(path_)) && fs::hard_link_count(path_) == 1);
#ifdef _WIN32
        Check(!(GetFileAttributesW(path_.c_str()) & FILE_ATTRIBUTE_REPARSE_POINT));
        std::ifstream input(path_, std::ios::binary);
        std::string bytes(Limit + 1, '\0');
        input.read(bytes.data(), bytes.size());
        Check(input.eof() && input.gcount() > 0);
        bytes.resize(static_cast<std::size_t>(input.gcount()));
        return bytes;
#else
        struct stat info{};
        Check(lstat(path_.parent_path().c_str(), &info) == 0 && S_ISDIR(info.st_mode) &&
              info.st_uid == geteuid() && !(info.st_mode & 0022));
        return Core::PrivateDirectory::Read(path_, Limit);
#endif
    }
};

namespace Import {
inline fs::path Path(const std::string& value) {
    Check(!value.empty() && value.find_first_of("\r\n\0", 0, 3) == value.npos);
#if defined(__cpp_char8_t)
    fs::path path(std::u8string(value.begin(), value.end()));
#else
    auto path = fs::u8path(value);
#endif
    Check(path.is_absolute() && path == path.lexically_normal() && path != path.root_path() &&
          std::distance(path.begin(), path.end()) <= 128);
    if (!path.has_filename()) path = path.parent_path();
#ifdef _WIN32
    Check(path.root_name().native().size() == 2 && path.root_name().native()[1] == L':' &&
          path.relative_path().native().find(L':') == std::wstring::npos);
#endif
    return path;
}

#ifndef _WIN32
using Descriptor = Core::PrivateDirectory::Descriptor;

// Anchor every component, including the parent of the selected download.
// A path check followed by a separate open would allow symlink substitution.
inline int Directory(const fs::path& path, bool create = false) {
    constexpr int flags = O_DIRECTORY | O_RDONLY | O_CLOEXEC | O_NOFOLLOW;
    if (path == path.root_path()) return open(path.c_str(), flags);
    const Descriptor parent(Directory(path.parent_path()));
    const auto name = path.filename();
    if (create) Check(mkdirat(parent.Get(), name.c_str(), 0700) == 0 || errno == EEXIST);
    return openat(parent.Get(), name.c_str(), flags);
}

inline std::string Read(int directory, const char* name, bool privateCopy) {
    struct stat status{};
    Check(fstatat(directory, name, &status, AT_SYMLINK_NOFOLLOW) == 0 && S_ISREG(status.st_mode));
    const Descriptor file(openat(directory, name, O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK));
    Check(fstat(file.Get(), &status) == 0 && S_ISREG(status.st_mode) && status.st_uid == geteuid() &&
          status.st_nlink == 1 && status.st_size > 0 && status.st_size <= static_cast<off_t>(Limit) &&
          !(status.st_mode & 0022) && (!privateCopy || (status.st_mode & 0777) == 0600));
    std::string bytes;
    char buffer[8192];
    for (;;) {
        const auto count = read(file.Get(), buffer, sizeof(buffer));
        if (count < 0 && errno == EINTR) continue;
        Check(count >= 0 && bytes.size() + static_cast<std::size_t>(count) <= Limit);
        if (!count) break;
        bytes.append(buffer, static_cast<std::size_t>(count));
    }
    Check(bytes.size() == static_cast<std::size_t>(status.st_size));
    return bytes;
}

inline std::string ReadSource(const fs::path& source) {
    const Descriptor folder(Directory(source.parent_path()));
    return Read(folder.Get(), source.filename().c_str(), false);
}

inline void CheckWorkspace(int dir) {
    struct stat status{};
    Check(fstat(dir, &status) == 0 && S_ISDIR(status.st_mode) &&
          status.st_uid == geteuid() && (status.st_mode & 0777) == 0700);
}

inline void Publish(const fs::path& destination, std::string_view bytes) {
    const Descriptor folder(Directory(destination.parent_path(), true));
    const int dir = folder.Get();
    CheckWorkspace(dir);
    struct stat status{};
    const auto target = destination.filename();
    if (fstatat(dir, target.c_str(), &status, AT_SYMLINK_NOFOLLOW) == 0) {
        Check(Read(dir, target.c_str(), true) == bytes);
        return;
    }
    Check(errno == ENOENT);
    const auto temporary = ".import-owner-" + std::to_string(getpid());
    const Descriptor file(openat(dir, temporary.c_str(),
        O_CREAT | O_EXCL | O_WRONLY | O_CLOEXEC | O_NOFOLLOW, 0600));
    try {
        Check(fchmod(file.Get(), 0600) == 0);
        while (!bytes.empty()) {
            const auto count = write(file.Get(), bytes.data(), bytes.size());
            if (count < 0 && errno == EINTR) continue;
            Check(count > 0);
            bytes.remove_prefix(static_cast<std::size_t>(count));
        }
        // linkat publishes a complete file and atomically refuses any existing name.
        Check(fsync(file.Get()) == 0 && linkat(dir, temporary.c_str(), dir, target.c_str(), 0) == 0);
    } catch (...) {
        unlinkat(dir, temporary.c_str(), 0);
        throw;
    }
    Check(unlinkat(dir, temporary.c_str(), 0) == 0 && fsync(dir) == 0);
}
#else
struct Handle {
    HANDLE value;
    ~Handle() { if (value && value != INVALID_HANDLE_VALUE) CloseHandle(value); }
};
struct Security {
    PSECURITY_DESCRIPTOR value = nullptr;
    ~Security() { if (value) LocalFree(value); }
};

inline void CheckOwner(HANDLE file, bool privateCopy) {
    Handle token{nullptr};
    Check(OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &token.value));
    DWORD length = 0;
    GetTokenInformation(token.value, TokenUser, nullptr, 0, &length);
    Check(length > 0);
    std::vector<BYTE> buffer(length);
    Check(GetTokenInformation(token.value, TokenUser, buffer.data(), length, &length));
    PSID owner = nullptr;
    PACL acl = nullptr;
    Security descriptor;
    Check(GetSecurityInfo(file, SE_FILE_OBJECT, OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION,
                          &owner, nullptr, &acl, nullptr, &descriptor.value) == ERROR_SUCCESS);
    Check(owner && EqualSid(owner, reinterpret_cast<TOKEN_USER*>(buffer.data())->User.Sid));
    if (privateCopy) {
        void* entry = nullptr;
        Check(acl && acl->AceCount == 1 && GetAce(acl, 0, &entry));
        const auto ace = static_cast<ACCESS_ALLOWED_ACE*>(entry);
        Check(ace->Header.AceType == ACCESS_ALLOWED_ACE_TYPE &&
              (EqualSid(owner, &ace->SidStart) || IsWellKnownSid(&ace->SidStart, WinCreatorOwnerRightsSid)));
    }
}

inline std::string Read(const fs::path& path, bool privateCopy) {
    Check(fs::canonical(path) == path && fs::is_regular_file(fs::symlink_status(path)));
    Handle file{CreateFileW(path.c_str(), GENERIC_READ, FILE_SHARE_READ, nullptr, OPEN_EXISTING,
                            FILE_FLAG_OPEN_REPARSE_POINT, nullptr)};
    BY_HANDLE_FILE_INFORMATION info{};
    Check(file.value != INVALID_HANDLE_VALUE && GetFileType(file.value) == FILE_TYPE_DISK &&
          GetFileInformationByHandle(file.value, &info) && !(info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) &&
          info.nNumberOfLinks == 1 && !info.nFileSizeHigh && info.nFileSizeLow && info.nFileSizeLow <= Limit);
    CheckOwner(file.value, privateCopy);
    std::string bytes(info.nFileSizeLow, '\0');
    DWORD count = 0;
    Check(ReadFile(file.value, bytes.data(), info.nFileSizeLow, &count, nullptr) && count == info.nFileSizeLow);
    return bytes;
}

inline std::string ReadSource(const fs::path& source) { return Read(source, false); }

inline void Publish(const fs::path& destination, std::string_view bytes) {
    const auto folder = destination.parent_path();
    Check(fs::canonical(folder.parent_path()) == folder.parent_path());
    Security security;
    Check(ConvertStringSecurityDescriptorToSecurityDescriptorW(
          L"D:P(A;;FA;;;OW)", SDDL_REVISION_1, &security.value, nullptr));
    SECURITY_ATTRIBUTES attributes{sizeof(SECURITY_ATTRIBUTES), security.value, FALSE};
    Check(CreateDirectoryW(folder.c_str(), &attributes) || GetLastError() == ERROR_ALREADY_EXISTS);
    Check(fs::canonical(folder) == folder && fs::is_directory(fs::symlink_status(folder)));
    Handle directory{CreateFileW(folder.c_str(), READ_CONTROL, FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr,
        OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, nullptr)};
    Check(directory.value != INVALID_HANDLE_VALUE &&
          !(GetFileAttributesW(folder.c_str()) & FILE_ATTRIBUTE_REPARSE_POINT));
    CheckOwner(directory.value, false);
    if (fs::exists(fs::symlink_status(destination))) {
        Check(Read(destination, true) == bytes);
        return;
    }
    const auto temporary = destination.wstring() + L".import";
    const auto file = CreateFileW(temporary.c_str(), GENERIC_WRITE, 0, &attributes, CREATE_NEW,
                                  FILE_ATTRIBUTE_NORMAL | FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
    Check(file != INVALID_HANDLE_VALUE);
    DWORD written = 0;
    const bool ok = WriteFile(file, bytes.data(), static_cast<DWORD>(bytes.size()), &written, nullptr)
                 && written == bytes.size() && FlushFileBuffers(file);
    if (!CloseHandle(file) || !ok || !MoveFileExW(temporary.c_str(), destination.c_str(), MOVEFILE_WRITE_THROUGH)) {
        DeleteFileW(temporary.c_str());
        Check(false);
    }
}
#endif
} // namespace Import

#ifndef _WIN32
// Match the owner's setup requirements before handing over the terminal.
inline std::string SetupWorkspace(const std::string& workspace) {
    const auto path = Import::Path(workspace);
    const Import::Descriptor dir(Import::Directory(path));
    Import::CheckWorkspace(dir.Get());
    return path.string();
}
#endif

inline std::string ImportOwnerPlan(const std::string& workspace, const std::string& source) {
    try {
        const auto destination = Import::Path(workspace) / "owner.infraboot";
        const auto selected = Import::Path(source);
        Check(selected.extension() == ".infraboot");
        const auto bytes = Import::ReadSource(selected);
        Draft::ValidateImport(bytes);
        Import::Publish(destination, bytes);
        const auto utf8 = destination.u8string();
        return std::string(utf8.begin(), utf8.end());
    } catch (const std::exception&) {
        throw std::runtime_error("Cannot import this owner plan. Check the file, permissions and workspace for an existing draft.");
    }
}

} // namespace CanvasCore::Client::OwnerPlan
