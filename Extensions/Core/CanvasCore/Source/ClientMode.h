#pragma once

#include <algorithm>
#include <filesystem>
#include <fstream>
#include <set>
#include <stdexcept>
#include <string>
#include <vector>

#include "ExtensionSpecific/NetworkCatalog.h"

namespace CanvasCore::Client {

enum class Mode { Local, Single, Multiple, SignIn, Network };

// Only explicit host assignments count. Autostarted dependencies are not
// assignments. A remote-only launcher or a connected peer never falls back
// to the local catalogue when a credential expires.
inline Mode ResolveMode(bool mesh, bool authenticated, bool admin, std::size_t assignments) {
    if (mesh || authenticated) return authenticated && admin ? Mode::Network : Mode::SignIn;
    if (assignments > 1) return Mode::Multiple;
    return assignments == 1 ? Mode::Single : Mode::Local;
}

inline bool KnownEndpoint(const std::vector<Core::NetworkEndpoint>& entries,
                          const std::string& id, const std::string& gateway) {
    return std::any_of(entries.begin(), entries.end(), [&](const auto& entry) {
        return entry.id == id && entry.gateway == gateway;
    });
}

inline std::vector<std::string> Assignments(const std::vector<std::string>& requested,
                                            const std::filesystem::path& path = "Configs/responsibilities.json") {
    std::vector<std::string> roles;
    if (std::filesystem::exists(path)) {
        if (!std::filesystem::is_regular_file(std::filesystem::symlink_status(path))
            || std::filesystem::file_size(path) > 16384) throw std::invalid_argument("Invalid responsibility file.");
        std::ifstream input(path);
        const auto data = nlohmann::json::parse(input);
        if (!data.is_object() || data.size() != 2 || !data.at("schema_version").is_number_integer() ||
            data.at("schema_version") != 1 || !data.at("extensions").is_array())
            throw std::invalid_argument("Invalid responsibility file.");
        roles = data.at("extensions").get<std::vector<std::string>>();
    }
    for (const auto& id : requested)
        if (std::find(roles.begin(), roles.end(), id) == roles.end()) roles.push_back(id);
    std::set<std::string> unique;
    for (const auto& id : roles) {
        if (roles.size() > 64 || id.empty() || id.size() > 128 ||
            id.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789_-") != std::string::npos ||
            !unique.insert(id).second) throw std::invalid_argument("Invalid or repeated responsibility.");
    }
    return roles;
}

} // namespace CanvasCore::Client
