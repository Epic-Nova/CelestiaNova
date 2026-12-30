#pragma once

#ifndef _WIN32
#include "CoreDNSPlan.h"
#include <optional>

namespace NovaCoreDNS {
using Json = nlohmann::json;
using Path = std::filesystem::path;
constexpr auto PluginImage = "celestia/coredns:1.15.0-redis-cache-1.3.2-rrl-ac1135e-pg1-geo2";
void BootstrapDocker();
Json Sanitize(const Json& spec);
Json Telemetry(const Json& spec);
Json Resolver(const std::string& action, const Path& profile = {});
Json InventoryPlan(const Path& root, const Path& inventory);
Json Join(const Path& root, const Path& configuration);
Json Sync(const Path& root, const std::string& action, const Plan* plan = nullptr,
          std::optional<std::uint32_t> generation = {});
Json Distribute(const Path& root, Json result);
void RequireLocalWriter(const Path& root, const Plan* local = nullptr);
void ConfigureCache(const Path& root, const Json& spec, const std::string& project, Json& services);
} // namespace NovaCoreDNS
#endif
