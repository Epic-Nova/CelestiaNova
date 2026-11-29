#pragma once

#include "IPulseTelemetryProvider.h"

#include <cstdint>
#include <filesystem>
#include <optional>

namespace PulseCore {

inline constexpr auto HostSource = "pulsecore.host";

struct CpuCounters {
    std::uint64_t Total;
    std::uint64_t Idle;
};

std::optional<double> CpuRatio(CpuCounters previous, CpuCounters current);

struct HostTelemetryBatch {
    std::vector<TelemetrySample> Samples;
    bool Complete = false;
};

class HostTelemetry {
public:
    HostTelemetryBatch Collect(const std::filesystem::path& diskPath, TelemetryTime now);
private:
    std::optional<CpuCounters> previousCpu_;
};

} // namespace PulseCore
