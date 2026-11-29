#pragma once

#include <chrono>
#include <cstddef>
#include <string>
#include <vector>

namespace PulseCore {

using TelemetryTime = std::chrono::time_point<std::chrono::system_clock, std::chrono::milliseconds>;

enum class MetricUnit {
    Ratio,
    Percent,
    Bytes,
    Kibibytes,
    Mebibytes,
    Count,
    Seconds,
    Milliseconds,
};

struct TelemetrySample {
    std::string SourceId;
    std::string MetricId;
    MetricUnit Unit = MetricUnit::Count;
    double Value = 0.0;
    TelemetryTime ObservedAt{};
};

struct TelemetryStream {
    std::string SourceId;
    std::string MetricId;
    MetricUnit Unit;
    TelemetryTime LatestObservation;
};

enum class IngestResult {
    Accepted,
    InvalidSample,
    OutsideRetention,
    ConflictingUnit,
    DuplicateTimestamp,
    CapacityReached,
    Unavailable,
};

// In-process extension contract. Network-facing services must enforce their own
// caller identity and authorization before delegating to a telemetry provider.
class IPulseTelemetryProvider {
public:
    virtual ~IPulseTelemetryProvider() = default;

    virtual IngestResult IngestTelemetry(const TelemetrySample& sample) = 0;
    virtual std::vector<TelemetryStream> ListTelemetryStreams() const = 0;
    // Returns the newest matching samples, in ascending timestamp order.
    virtual std::vector<TelemetrySample> QueryTelemetry(
        const std::string& sourceId, const std::string& metricId,
        TelemetryTime since, std::size_t limit) const = 0;
};

} // namespace PulseCore
