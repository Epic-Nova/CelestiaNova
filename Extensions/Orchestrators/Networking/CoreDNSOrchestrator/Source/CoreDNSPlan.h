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
    std::uint32_t ttl, refresh, retry, expire, minimum;
    std::vector<std::string> records;
    std::string geo;
};

struct Plan {
    nlohmann::json specification;
    std::string bindAddress;
    std::uint16_t port;
    std::vector<Zone> zones;
};

#ifndef _WIN32
std::uint32_t ApplyReplica(const std::filesystem::path& root, const Plan& plan, std::uint32_t incoming);
nlohmann::json Show(const std::filesystem::path& root, const std::string& revision, bool render = false);
std::uint32_t Change(const std::filesystem::path& root, const std::filesystem::path& file, std::uint32_t expected);
#endif
std::string RenderZone(const Zone& zone, std::uint32_t serial);
Plan ParsePlan(const std::string& contents);
Plan ReadPlan(const std::filesystem::path& file);
nlohmann::json ImportQuickStart(const std::filesystem::path& file, std::string origin);
std::uint32_t ParseRevision(const std::string& value);
nlohmann::json RenderPlan(const Plan& plan);
std::uint32_t Apply(const std::filesystem::path& root, const Plan& plan, std::uint32_t expected);
std::uint32_t Rollback(const std::filesystem::path& root, std::uint32_t revision, std::uint32_t expected);

} // namespace NovaCoreDNS
