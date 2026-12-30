#pragma once

#include <algorithm>
#include <array>
#include <filesystem>
#include <fstream>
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
    {"repository", "Repository", "https://github.com/org/project.git"},
    {"ref", "Commit", "40 lowercase hex digits"},
    {"context", "Build context", ". or a project directory"},
    {"dockerfile", "Dockerfile", "Dockerfile or the preset recipe"},
    {"env_file", "Environment file", "env/service.env"},
    {"domain", "Domain", "app.example.test"},
    {"port", "Container port", "8080"}
}};

struct Service {
    std::string id;
    std::size_t node;
    bool enabled;
    std::array<std::string, Fields.size()> values;

    std::string Missing() const {
        std::string missing;
        if (enabled) for (std::size_t i = 0; i < values.size(); ++i)
            if (values[i].empty()) missing += (missing.empty() ? "" : ", ") + std::string(Fields[i].label);
        return missing;
    }
};

inline void Check(bool success) {
    if (!success) throw std::invalid_argument("Invalid owner plan.");
}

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

class Draft {
public:
    std::vector<Service> services;

    explicit Draft(const fs::path& file) : path_(file), original_(Read()) {
        std::vector<std::set<std::string>> keys;
        document_ = Json::parse(original_, [&](int depth, Json::parse_event_t event, Json& item) {
            Check(depth <= 16);
            if (event == Json::parse_event_t::object_start) keys.emplace_back();
            if (event == Json::parse_event_t::key) Check(keys.back().insert(item.get<std::string>()).second);
            if (event == Json::parse_event_t::object_end) keys.pop_back();
            return true;
        });
        Check(document_.at("version") == 2 && document_.at("catalog").at("base_url") == "https://owner.invalid");
        const auto& nodes = document_.at("nodes");
        Check(nodes.is_array() && nodes.size() <= 128);
        std::set<std::string> ids;
        for (std::size_t i = 0; i < nodes.size(); ++i) {
            const auto& node = nodes.at(i);
            const auto id = node.at("id").get<std::string>();
            Check(!id.empty() && id.size() <= 48 && ids.insert(id).second &&
                  id.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789-") == id.npos);
            if (!node.contains("source")) continue;
            const auto& source = node.at("source");
            Check(source.is_object() && source.size() == Fields.size() + 1);
            Service service{id, i, source.at("enabled").get<bool>(), {}};
            for (std::size_t n = 0; n < Fields.size(); ++n) {
                service.values[n] = source.at(Fields[n].key).get<std::string>();
                CheckField(Fields[n].key, service.values[n]);
            }
            services.push_back(std::move(service));
        }
        Check(!services.empty());
    }

    std::size_t Incomplete() const {
        return std::count_if(services.begin(), services.end(), [](const auto& entry) {
            return !entry.Missing().empty();
        });
    }

    void Save() {
        for (const auto& entry : services) {
            auto& target = document_.at("nodes").at(entry.node).at("source");
            target.at("enabled") = entry.enabled;
            for (std::size_t n = 0; n < Fields.size(); ++n) {
                CheckField(Fields[n].key, entry.values[n]);
                target.at(Fields[n].key) = entry.values[n];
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
    }

private:
    static constexpr std::size_t Limit = 262144;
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

} // namespace CanvasCore::Client::OwnerPlan
