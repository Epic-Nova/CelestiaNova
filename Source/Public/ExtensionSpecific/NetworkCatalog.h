#pragma once

#include <algorithm>
#include <charconv>
#include <filesystem>
#include <fstream>
#include <set>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

#include "json.hpp"

namespace Core {

struct NetworkEndpoint {
    std::string id;
    std::string label;
    std::string gateway;
};

// The catalogue selects an origin, never an identity or authorization grant.
// Keep the exact same matching rules on selection and credential restore.
inline bool NetworkOriginAllowed(std::string_view origin, bool local) {
    if (origin.size() > 267 || origin.substr(0, 8) != "https://") return false;
    auto host = origin.substr(8);
    const auto colon = host.find(':');
    if (colon != std::string_view::npos) {
        const auto port = host.substr(colon + 1);
        if (port.empty() || port.front() == '0') return false;
        unsigned value = 0;
        const auto parsed = std::from_chars(port.data(), port.data() + port.size(), value);
        if (parsed.ec != std::errc{} || parsed.ptr != port.data() + port.size() || value > 65535) return false;
        host = host.substr(0, colon);
    }
    if (local) return host == "localhost" || host == "127.0.0.1";
    if (host.size() > 253 || host.find('.') == std::string_view::npos || host.back() == '.') return false;
    while (!host.empty()) {
        const auto separator = host.find('.');
        const auto label = host.substr(0, separator);
        if (label.empty() || label.size() > 63 || label.front() == '-' || label.back() == '-' ||
            label.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789-") != std::string_view::npos) return false;
        if (separator == std::string_view::npos)
            return label != "localhost" && label.find_first_of("abcdefghijklmnopqrstuvwxyz") != std::string_view::npos;
        host.remove_prefix(separator + 1);
    }
    return false;
}

inline std::vector<NetworkEndpoint> LoadNetworkCatalog(const std::filesystem::path& path = "Configs/networks.json") {
    std::vector<NetworkEndpoint> entries{
        {"epic-nova", "Epic Nova", "https://gateway.api.epicnova.net"},
        {"local-dev", "Local development", "https://localhost:8443"}
    };
    if (!std::filesystem::exists(path)) return entries;
    const auto check = [](bool valid) {
        if (!valid) throw std::invalid_argument("Check Configs/networks.json.");
    };
    check(std::filesystem::is_regular_file(std::filesystem::symlink_status(path))
          && std::filesystem::file_size(path) <= 65536);
    std::ifstream input(path);
    const auto data = nlohmann::json::parse(input);
    check(data.is_object() && data.at("schema_version").is_number_integer() && data.at("schema_version") == 1
          && data.at("networks").is_array() && data.at("networks").size() <= 32);
    if (data.contains("local_dev_gateway")) {
        entries[1].gateway = data.at("local_dev_gateway").get<std::string>();
        check(NetworkOriginAllowed(entries[1].gateway, true));
    }
    std::set<std::string> ids, origins, labels;
    for (const auto& entry : entries) {
        ids.insert(entry.id);
        origins.insert(entry.gateway);
        labels.insert(entry.label);
    }
    for (const auto& row : data.at("networks")) {
        check(row.is_object() && row.size() == 4 && row.at("party") == "second");
        NetworkEndpoint entry{row.at("id").get<std::string>(), row.at("label").get<std::string>(),
                              row.at("gateway").get<std::string>()};
        check(!entry.id.empty() && entry.id.size() <= 63 && entry.id.front() != '-' && entry.id.back() != '-'
              && entry.id.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789-") == std::string::npos
              && !entry.label.empty() && entry.label.size() <= 64 && entry.label.front() != ' ' && entry.label.back() != ' '
              && entry.label.find_first_of("\x1b\x7f") == std::string::npos
              && std::none_of(entry.label.begin(), entry.label.end(), [](unsigned char ch) { return ch < 32; })
              && NetworkOriginAllowed(entry.gateway, false) && ids.insert(entry.id).second
              && origins.insert(entry.gateway).second && labels.insert(entry.label).second);
        entries.push_back(std::move(entry));
    }
    return entries;
}

} // namespace Core
