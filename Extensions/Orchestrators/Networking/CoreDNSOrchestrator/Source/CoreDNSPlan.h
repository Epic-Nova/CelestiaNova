#pragma once

#include "json.hpp"

#include <cstdint>
#include <filesystem>
#include <string>
#include <vector>

namespace NovaCoreDNS {

struct Zone {
    std::string name;
    std::string primaryNameServer;
    std::string responsibleMailbox;
    std::vector<std::string> records;
};

struct Plan {
    nlohmann::json specification;
    std::string bindAddress;
    std::uint16_t port;
    std::vector<Zone> zones;
};

Plan ReadPlan(const std::filesystem::path& file);
std::uint32_t ParseRevision(const std::string& value);
nlohmann::json RenderPlan(const Plan& plan);
std::uint32_t Apply(const std::filesystem::path& root, const Plan& plan, std::uint32_t expected);
std::uint32_t Rollback(const std::filesystem::path& root, std::uint32_t revision, std::uint32_t expected);

} // namespace NovaCoreDNS
