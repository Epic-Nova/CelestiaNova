#pragma once

#include <chrono>
#include <cstddef>
#include <cstdint>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

namespace MeshCore {

using MeshRegistryClock = std::chrono::system_clock;
inline constexpr std::size_t MaxMeshRegistryResponseBytes = 1024 * 1024;

struct MeshRegistryLease {
    std::string instanceId;
    std::string health;
    MeshRegistryClock::time_point expiresAt;
};

struct MeshElection {
    std::uint64_t term;
    std::string candidate;
    std::string primary;
    MeshRegistryClock::time_point expiresAt{};
};

struct MeshRegistrySnapshot {
    std::vector<MeshRegistryLease> leases;
    std::optional<MeshElection> election;
};

std::optional<MeshElection> ParseMeshHeartbeatElection(std::string_view body);
std::optional<MeshRegistrySnapshot> ParseMeshRegistrySnapshot(std::string_view body);

} // namespace MeshCore
