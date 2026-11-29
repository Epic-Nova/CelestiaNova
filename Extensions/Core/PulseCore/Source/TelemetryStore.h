#pragma once

#include "IPulseTelemetryProvider.h"

#include <deque>
#include <filesystem>
#include <map>
#include <mutex>
#include <utility>

namespace PulseCore {

class TelemetryStore {
public:
    static constexpr std::size_t MaxStreams = 128;
    static constexpr std::size_t MaxSamplesPerStream = 120;
    static constexpr auto MaxAge = std::chrono::hours(24);

    IngestResult Add(const TelemetrySample& sample, TelemetryTime now);
    std::vector<TelemetryStream> Streams(TelemetryTime now) const;
    std::vector<TelemetrySample> Query(const std::string& sourceId, const std::string& metricId,
        TelemetryTime since, std::size_t maximum, TelemetryTime now) const;

    bool Restore(const std::filesystem::path& path, TelemetryTime now);
    bool Save(const std::filesystem::path& path, TelemetryTime now) const;

private:
    using StreamKey = std::pair<std::string, std::string>;
    struct Datum {
        TelemetryTime ObservedAt;
        double Value;
    };
    struct Series {
        MetricUnit Unit;
        std::deque<Datum> Observations;
    };

    mutable std::mutex mutex_;
    std::map<StreamKey, Series> series_;
};

} // namespace PulseCore
