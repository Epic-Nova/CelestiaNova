#pragma once

#include "ClientMode.h"
#include <cstdlib>
#ifndef _WIN32
#include <sys/stat.h>
#include <unistd.h>
#endif

namespace CanvasCore::Client {

namespace Discovery {
namespace fs = std::filesystem;
using Json = nlohmann::json;

inline void Check(bool value) {
    if (!value) throw std::invalid_argument("Invalid managed host assignment.");
}

// Discovery can open a local extension without an extra confirmation.
// Do not let symlinks or another user's writable status files select it.
inline void Trusted(const fs::path& path, bool directory = false) {
    const auto status = fs::symlink_status(path);
    Check(directory ? fs::is_directory(status) : fs::is_regular_file(status));
    Check(fs::canonical(path) == fs::absolute(path).lexically_normal());
#ifndef _WIN32
    struct stat info{};
    Check(lstat(path.c_str(), &info) == 0 && (info.st_uid == geteuid() || info.st_uid == 0) &&
          !(info.st_mode & (S_IWGRP | S_IWOTH)));
#endif
}

inline Json Read(const fs::path& path) {
    Trusted(path.parent_path(), true);
    Trusted(path);
    Check(fs::file_size(path) <= 512 * 1024);
    std::ifstream input(path);
    return Json::parse(input, [](int depth, auto, auto&) { Check(depth <= 12); return true; });
}

inline std::vector<std::string> Ids(const Json& values) {
    Check(values.is_array() && values.size() <= 256);
    return values.get<std::vector<std::string>>();
}

inline void Add(std::vector<std::string>& roles, const std::string& id) {
    Check(!id.empty() && id.size() <= 128 &&
          id.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789_-") == std::string::npos);
    if (std::find(roles.begin(), roles.end(), id) == roles.end()) roles.push_back(id);
    Check(roles.size() <= 64);
}

inline void Shipping(std::vector<std::string>& roles, const fs::path& role,
                     const std::vector<std::string>* installed = nullptr) {
    const auto profile = role / "share/celestianova/shipping-extensions.json";
    if (!installed && !fs::exists(profile)) return;
    const auto data = Read(profile);
    Check(data.at("schema_version") == 1);
    const auto roots = Ids(data.at("requested"));
    const auto ids = Ids(data.at("extensions"));
    Check(!roots.empty() && (!installed || std::is_permutation(ids.begin(), ids.end(), installed->begin(), installed->end())));
    for (const auto& id : roots) {
        Check(std::find(ids.begin(), ids.end(), id) != ids.end());
        Add(roles, id);
    }
}

inline void Fleet(std::vector<std::string>& roles, const fs::path& root) {
    if (root.empty() || !fs::exists(root / "journal")) return;
    Trusted(root, true);
    Trusted(root / "journal", true);
    std::set<fs::path> receipts;
    for (const auto& item : fs::directory_iterator(root / "journal")) {
        if (item.path().extension() != ".json") continue;
        receipts.insert(item.path());
        Check(receipts.size() <= 128);
    }
    for (const auto& path : receipts) {
        const auto state = Read(path);
        if (state.value("retired", false)) continue;
        const auto& active = state.at("active");
        const auto uid = active.at("id").get<std::string>();
        Check(uid.size() == 32 && uid.find_first_not_of("0123456789abcdef") == std::string::npos);
        const auto ids = Ids(active.at("extensions"));
        // The journal only identifies the active role. Dependencies in
        // active.extensions, pending versions and staged trees are not roots.
        Shipping(roles, root / "instances" / uid, &ids);
    }
}

inline void Service(std::vector<std::string>& roles, const fs::path& status, std::int64_t now) {
    if (!fs::exists(status)) return;
    const auto data = Read(status);
    if (!data.contains("managed")) return; // legacy or --run-once snapshot
    const auto& managed = data.at("managed");
    Check(managed.at("schema_version") == 1 && managed.at("running").is_boolean());
    if (!managed.at("running").get<bool>()) return;
    const auto issued = managed.at("captured_at").get<std::int64_t>();
    const auto expires = managed.at("expires_at").get<std::int64_t>();
    if (expires <= now) return;
    Check(issued > 0 && issued <= now + 5 && expires > issued && expires - issued <= 7210);
    std::set<std::string> loaded;
    for (const auto& item : data.at("extensions"))
        if (item.at("loaded") == true) loaded.insert(item.at("id").get<std::string>());
    for (const auto& id : Ids(managed.at("requested"))) {
        Check(loaded.count(id) == 1);
        Add(roles, id);
    }
}

inline fs::path Override(const char* variable, fs::path fallback) {
    if (const auto* path = std::getenv(variable); path && *path) {
        Check(fs::path(path).is_absolute());
        return path;
    }
    return fallback;
}

} // namespace Discovery

inline std::vector<std::string> HostAssignments(const std::vector<std::string>& requested) {
    auto roles = Assignments(requested);
    Discovery::Shipping(roles, std::filesystem::current_path());
#ifdef __linux__
    const auto defaultFleet = std::filesystem::path("/var/lib/celestia-fleet");
#else
    const auto defaultFleet = std::filesystem::path{};
#endif
    Discovery::Fleet(roles, Discovery::Override("CELESTIA_FLEET_ROOT", defaultFleet));
    const auto status = Discovery::Override("CELESTIA_DISCOVERY_STATUS_FILE", "Runtime/status/service-status.json");
    Discovery::Service(roles, status, Core::NetworkDirectory::Now());
    return roles;
}

} // namespace CanvasCore::Client
