#pragma once

#include "VerticalScalingPolicy.h"

#include <optional>
#include <string>
#include <string_view>

namespace AstraScale {

inline constexpr std::size_t MaximumProfileBytes = 16384;
inline constexpr std::size_t MaximumStatsBytes = 65536;

bool IsShardId(std::string_view value);
bool IsContainerId(std::string_view value);

// The caller supplies the Shard ID from its own installation or workload
// identity. The decoder checks binding and policy shape, and performs no login.
std::optional<VerticalScalingPolicy> DecodeShardScalingProfile(
    std::string_view profileJson, std::string_view expectedShard);

// The host hands off the Auth response as a protected local file.
std::optional<VerticalScalingPolicy> ReadLocalShardScalingProfile(
    const char* path, std::string_view expectedShard);

struct ObservedContainer {
    WorkloadResources limits;
    std::string startedAt;
};

std::optional<ObservedContainer> DecodeContainerObservation(
    std::string_view inspectJson, std::string_view expectedId, std::string_view expectedShard);
std::optional<WorkloadResources> DecodeContainerUsage(
    std::string_view statsJson, std::string_view expectedId, WorkloadResources limits);

const char* OutcomeName(VerticalScalingOutcome outcome);

} // namespace AstraScale
