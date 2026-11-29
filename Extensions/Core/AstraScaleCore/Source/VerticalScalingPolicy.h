#pragma once

#include <algorithm>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <optional>
#include <vector>

namespace AstraScale {

using MeasurementTime = std::chrono::steady_clock::time_point;
inline constexpr std::size_t MaximumSampleCount = 12;
inline constexpr auto MaximumSampleAge = std::chrono::minutes{5};
inline constexpr auto MaximumCooldown = std::chrono::hours{24};

struct WorkloadResources {
    std::uint64_t cpuMillicores = 0;
    std::uint64_t memoryBytes = 0;
};

struct ResourceRange {
    std::uint64_t minimum = 0;
    std::uint64_t maximum = 0;
    std::uint64_t step = 0;
};

struct VerticalScalingPolicy {
    bool enabled = false;
    ResourceRange cpuMillicores;
    ResourceRange memoryBytes;
    unsigned scaleUpPercent = 80;
    unsigned scaleDownPercent = 30;
    std::size_t consecutiveSamples = 3;
    std::chrono::seconds maxSampleAge{30};
    std::chrono::seconds cooldown{60};
};

struct WorkloadSample {
    MeasurementTime measuredAt;
    WorkloadResources usage;
};

enum class VerticalScalingOutcome {
    Disabled,
    InvalidPolicy,
    InvalidCurrentLimits,
    Cooldown,
    InsufficientFreshSamples,
    Hold,
    AtLimit,
    Increase,
    Decrease,
};

struct VerticalScalingDecision {
    VerticalScalingOutcome outcome;
    WorkloadResources recommended;
};

namespace Detail {

inline bool IsValid(const ResourceRange& range) {
    return range.minimum > 0 && range.minimum <= range.maximum && range.step > 0;
}

inline bool Contains(const ResourceRange& range, std::uint64_t value) {
    return value >= range.minimum && value <= range.maximum;
}

inline std::uint64_t PercentFloor(std::uint64_t value, unsigned percent) {
    return value / 100 * percent + (value % 100 * percent) / 100;
}

inline std::uint64_t PercentCeiling(std::uint64_t value, unsigned percent) {
    return value / 100 * percent + (value % 100 * percent + 99) / 100;
}

inline std::uint64_t Increase(std::uint64_t current, const ResourceRange& range) {
    return current + std::min(range.maximum - current, range.step);
}

inline std::uint64_t SafeDecrease(std::uint64_t current, const ResourceRange& range,
                                  std::uint64_t peakUsage, unsigned scaleUpPercent) {
    const auto candidate = current - std::min(current - range.minimum, range.step);
    return peakUsage < PercentCeiling(candidate, scaleUpPercent) ? candidate : current;
}

template <class Duration>
inline MeasurementTime LowerTimeBound(MeasurementTime now, Duration elapsed) {
    return now < MeasurementTime::min() + elapsed ? MeasurementTime::min() : now - elapsed;
}

} // namespace Detail

inline bool IsValidVerticalScalingPolicy(const VerticalScalingPolicy& policy) {
    return Detail::IsValid(policy.cpuMillicores) && Detail::IsValid(policy.memoryBytes) &&
        policy.scaleUpPercent <= 100 && policy.scaleDownPercent < policy.scaleUpPercent &&
        policy.consecutiveSamples > 0 && policy.consecutiveSamples <= MaximumSampleCount &&
        policy.maxSampleAge.count() > 0 && policy.maxSampleAge <= MaximumSampleAge &&
        policy.cooldown.count() >= 0 && policy.cooldown <= MaximumCooldown;
}

// Expects chronological workload samples and the time of the last applied limit change.
// Returns advice only. The caller owns workload identity, metrics collection and actuation.
inline VerticalScalingDecision EvaluateVerticalScaling(
    const VerticalScalingPolicy& policy, WorkloadResources current,
    const std::vector<WorkloadSample>& samples, MeasurementTime now,
    std::optional<MeasurementTime> lastApplied = std::nullopt) {
    if (!policy.enabled) {
        return {VerticalScalingOutcome::Disabled, current};
    }
    if (!IsValidVerticalScalingPolicy(policy)) {
        return {VerticalScalingOutcome::InvalidPolicy, current};
    }
    if (!Detail::Contains(policy.cpuMillicores, current.cpuMillicores)
        || !Detail::Contains(policy.memoryBytes, current.memoryBytes)) {
        return {VerticalScalingOutcome::InvalidCurrentLimits, current};
    }
    if (lastApplied && *lastApplied > Detail::LowerTimeBound(now, policy.cooldown)) {
        return {VerticalScalingOutcome::Cooldown, current};
    }
    if (samples.size() < policy.consecutiveSamples) {
        return {VerticalScalingOutcome::InsufficientFreshSamples, current};
    }

    const auto cpuHighThreshold = Detail::PercentCeiling(current.cpuMillicores, policy.scaleUpPercent);
    const auto cpuLowThreshold = Detail::PercentFloor(current.cpuMillicores, policy.scaleDownPercent);
    const auto memoryHighThreshold = Detail::PercentCeiling(current.memoryBytes, policy.scaleUpPercent);
    const auto memoryLowThreshold = Detail::PercentFloor(current.memoryBytes, policy.scaleDownPercent);
    bool cpuHigh = true;
    bool cpuLow = true;
    bool memoryHigh = true;
    bool memoryLow = true;
    WorkloadResources peak;
    auto previous = lastApplied;
    const auto oldest = Detail::LowerTimeBound(now, policy.maxSampleAge);
    for (auto index = samples.size() - policy.consecutiveSamples; index < samples.size(); ++index) {
        const auto& sample = samples[index];
        if (sample.measuredAt > now || sample.measuredAt < oldest
            || (previous && sample.measuredAt <= *previous)) {
            return {VerticalScalingOutcome::InsufficientFreshSamples, current};
        }

        previous = sample.measuredAt;
        cpuHigh = cpuHigh && sample.usage.cpuMillicores >= cpuHighThreshold;
        cpuLow = cpuLow && sample.usage.cpuMillicores <= cpuLowThreshold;
        memoryHigh = memoryHigh && sample.usage.memoryBytes >= memoryHighThreshold;
        memoryLow = memoryLow && sample.usage.memoryBytes <= memoryLowThreshold;
        peak.cpuMillicores = std::max(peak.cpuMillicores, sample.usage.cpuMillicores);
        peak.memoryBytes = std::max(peak.memoryBytes, sample.usage.memoryBytes);
    }

    WorkloadResources recommended = current;
    if (cpuHigh || memoryHigh) {
        if (cpuHigh) {
            recommended.cpuMillicores = Detail::Increase(current.cpuMillicores, policy.cpuMillicores);
        }
        if (memoryHigh) {
            recommended.memoryBytes = Detail::Increase(current.memoryBytes, policy.memoryBytes);
        }
        const bool changed = recommended.cpuMillicores != current.cpuMillicores
                          || recommended.memoryBytes != current.memoryBytes;
        return {changed ? VerticalScalingOutcome::Increase : VerticalScalingOutcome::AtLimit, recommended};
    }

    // A transient spike does not trigger an increase or a reduction.
    if (peak.cpuMillicores >= cpuHighThreshold || peak.memoryBytes >= memoryHighThreshold) {
        return {VerticalScalingOutcome::Hold, current};
    }
    if (cpuLow) {
        recommended.cpuMillicores = Detail::SafeDecrease(current.cpuMillicores, policy.cpuMillicores,
                                                         peak.cpuMillicores, policy.scaleUpPercent);
    }
    if (memoryLow) {
        recommended.memoryBytes = Detail::SafeDecrease(current.memoryBytes, policy.memoryBytes,
                                                        peak.memoryBytes, policy.scaleUpPercent);
    }
    const bool changed = recommended.cpuMillicores != current.cpuMillicores
                      || recommended.memoryBytes != current.memoryBytes;
    return {changed ? VerticalScalingOutcome::Decrease : VerticalScalingOutcome::Hold, recommended};
}

} // namespace AstraScale
