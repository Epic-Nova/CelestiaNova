#include "TelemetryStore.h"

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <fstream>
#include <optional>
#include <string_view>

#include <json.hpp>

namespace PulseCore {
namespace {
using Json = nlohmann::json;
constexpr auto FutureTolerance = std::chrono::seconds(5);
constexpr std::uintmax_t MaxSnapshotSize = 1024 * 1024;

bool IsIdentifier(std::string_view value) {
    if (value.empty() || value.size() > 64) return false;
    const auto alphanumeric = [](char ch) {
        return (ch >= 'a' && ch <= 'z') || (ch >= '0' && ch <= '9');
    };
    return alphanumeric(value.front()) && alphanumeric(value.back()) &&
        std::all_of(value.begin(), value.end(), [&](char ch) {
            return alphanumeric(ch) || ch == '.' || ch == '-' || ch == '_';
        });
}

bool Normalize(TelemetrySample& sample) {
    if (!std::isfinite(sample.Value) || sample.Value < 0) return false;
    switch (sample.Unit) {
        case MetricUnit::Percent:
            sample.Value /= 100;
            sample.Unit = MetricUnit::Ratio;
            break;
        case MetricUnit::Kibibytes:
            sample.Value *= 1024;
            sample.Unit = MetricUnit::Bytes;
            break;
        case MetricUnit::Mebibytes:
            sample.Value *= 1024 * 1024;
            sample.Unit = MetricUnit::Bytes;
            break;
        case MetricUnit::Milliseconds:
            sample.Value /= 1000;
            sample.Unit = MetricUnit::Seconds;
            break;
        case MetricUnit::Ratio:
        case MetricUnit::Bytes:
        case MetricUnit::Count:
        case MetricUnit::Seconds:
            break;
        default:
            return false;
    }
    return std::isfinite(sample.Value) && (sample.Unit != MetricUnit::Ratio || sample.Value <= 1);
}

const char* UnitName(MetricUnit unit) {
    switch (unit) {
        case MetricUnit::Ratio: return "ratio";
        case MetricUnit::Bytes: return "bytes";
        case MetricUnit::Count: return "count";
        case MetricUnit::Seconds: return "seconds";
        default: return "";
    }
}

std::optional<MetricUnit> ParseUnit(const Json& entry) {
    if (entry == "ratio") return MetricUnit::Ratio;
    if (entry == "bytes") return MetricUnit::Bytes;
    if (entry == "count") return MetricUnit::Count;
    if (entry == "seconds") return MetricUnit::Seconds;
    return std::nullopt;
}
} // namespace

IngestResult TelemetryStore::Add(const TelemetrySample& input, TelemetryTime now) {
    if (!IsIdentifier(input.SourceId) || !IsIdentifier(input.MetricId)) return IngestResult::InvalidSample;
    TelemetrySample sample = input;
    if (!Normalize(sample)) return IngestResult::InvalidSample;
    const auto oldest = now - MaxAge;
    if (sample.ObservedAt < oldest || sample.ObservedAt > now + FutureTolerance) {
        return IngestResult::OutsideRetention;
    }

    std::lock_guard<std::mutex> guard(mutex_);
    const StreamKey key{sample.SourceId, sample.MetricId};
    auto entry = series_.find(key);
    if (entry != series_.end() && entry->second.Observations.back().ObservedAt < oldest) {
        series_.erase(entry);
        entry = series_.end();
    }
    if (entry == series_.end()) {
        for (auto existing = series_.begin(); existing != series_.end();) {
            if (existing->second.Observations.back().ObservedAt < oldest) existing = series_.erase(existing);
            else ++existing;
        }
        if (series_.size() == MaxStreams) return IngestResult::CapacityReached;
        series_.emplace(key, Series{sample.Unit, {{sample.ObservedAt, sample.Value}}});
        return IngestResult::Accepted;
    }

    auto& series = entry->second;
    if (series.Unit != sample.Unit) return IngestResult::ConflictingUnit;
    auto& observations = series.Observations;
    while (!observations.empty() && observations.front().ObservedAt < oldest) observations.pop_front();
    const auto position = std::lower_bound(observations.begin(), observations.end(), sample.ObservedAt,
        [](const Datum& datum, TelemetryTime when) { return datum.ObservedAt < when; });
    if (position != observations.end() && position->ObservedAt == sample.ObservedAt) return IngestResult::DuplicateTimestamp;
    if (observations.size() == MaxSamplesPerStream && position == observations.begin()) return IngestResult::OutsideRetention;
    observations.insert(position, {sample.ObservedAt, sample.Value});
    if (observations.size() > MaxSamplesPerStream) observations.pop_front();
    return IngestResult::Accepted;
}

std::vector<TelemetryStream> TelemetryStore::Streams(TelemetryTime now) const {
    std::lock_guard<std::mutex> guard(mutex_);
    std::vector<TelemetryStream> result;
    for (const auto& item : series_) {
        const auto latest = item.second.Observations.back().ObservedAt;
        if (latest >= now - MaxAge) result.push_back({item.first.first, item.first.second, item.second.Unit, latest});
    }
    return result;
}

std::vector<TelemetrySample> TelemetryStore::Query(const std::string& sourceId, const std::string& metricId,
    TelemetryTime since, std::size_t maximum, TelemetryTime now) const {
    if (maximum == 0 || !IsIdentifier(sourceId) || !IsIdentifier(metricId)) return {};
    std::lock_guard<std::mutex> guard(mutex_);
    const auto found = series_.find({sourceId, metricId});
    if (found == series_.end()) return {};
    const auto& series = found->second;
    const auto oldest = std::max(since, now - MaxAge);
    std::vector<TelemetrySample> result;
    result.reserve(std::min(maximum, series.Observations.size()));
    for (auto entry = series.Observations.rbegin(); entry != series.Observations.rend(); ++entry) {
        if (result.size() == maximum || entry->ObservedAt < oldest) break;
        result.push_back({sourceId, metricId, series.Unit, entry->Value, entry->ObservedAt});
    }
    std::reverse(result.begin(), result.end());
    return result;
}

bool TelemetryStore::Restore(const std::filesystem::path& path, TelemetryTime now) {
    try {
        const auto status = std::filesystem::symlink_status(path);
        if (!std::filesystem::exists(status)) return true;
        if (!std::filesystem::is_regular_file(status) || std::filesystem::file_size(path) > MaxSnapshotSize) return false;
        std::ifstream stream(path, std::ios::binary);
        const auto document = Json::parse(stream, nullptr, false);
        if (!document.is_object() || !document.contains("version") ||
            !document["version"].is_number_integer() || document["version"] != 1 ||
            !document.contains("streams")) return false;
        const auto& streams = document["streams"];
        if (!streams.is_array() || streams.size() > MaxStreams) return false;

        TelemetryStore restored;
        std::map<StreamKey, bool> encountered;
        for (const auto& streamRecord : streams) {
            if (!streamRecord.is_array() || streamRecord.size() != 4 ||
                !streamRecord[0].is_string() || !streamRecord[1].is_string()) return false;
            const auto& source = streamRecord[0].get_ref<const std::string&>();
            const auto& metric = streamRecord[1].get_ref<const std::string&>();
            const auto unit = ParseUnit(streamRecord[2]);
            const auto& observations = streamRecord[3];
            if (!IsIdentifier(source) || !IsIdentifier(metric) || !unit ||
                !observations.is_array() || observations.empty() || observations.size() > MaxSamplesPerStream ||
                !encountered.emplace(StreamKey{source, metric}, true).second) return false;
            for (const auto& datum : observations) {
                if (!datum.is_array() || datum.size() != 2 || !datum[0].is_number_integer() ||
                    !datum[1].is_number()) return false;
                const TelemetryTime observation{std::chrono::milliseconds(datum[0].get<std::int64_t>())};
                const auto result = restored.Add({source, metric, *unit, datum[1].get<double>(), observation}, now);
                if (result != IngestResult::Accepted && result != IngestResult::OutsideRetention) return false;
            }
        }
        std::lock_guard<std::mutex> guard(mutex_);
        series_.swap(restored.series_);
        return true;
    } catch (...) {
        return false;
    }
}

bool TelemetryStore::Save(const std::filesystem::path& path, TelemetryTime now) const {
    auto staging = path;
    staging += ".tmp";
    try {
        Json streams = Json::array();
        {
            std::lock_guard<std::mutex> guard(mutex_);
            for (const auto& item : series_) {
                Json observations = Json::array();
                for (const auto& datum : item.second.Observations) {
                    if (datum.ObservedAt < now - MaxAge) continue;
                    observations.push_back(Json::array({datum.ObservedAt.time_since_epoch().count(), datum.Value}));
                }
                if (!observations.empty()) {
                    streams.push_back(Json::array({item.first.first, item.first.second,
                        UnitName(item.second.Unit), std::move(observations)}));
                }
            }
        }
        std::filesystem::create_directories(path.parent_path());
        const auto snapshot = Json{{"version", 1}, {"streams", std::move(streams)}}.dump();
        if (snapshot.size() > MaxSnapshotSize) return false;
        const auto stagingStatus = std::filesystem::symlink_status(staging);
        if (std::filesystem::exists(stagingStatus) && !std::filesystem::is_regular_file(stagingStatus)) return false;
        std::ofstream stream(staging, std::ios::trunc | std::ios::binary);
        stream << snapshot;
        stream.close();
        if (!stream) return false;
        std::filesystem::rename(staging, path);
        return true;
    } catch (...) {
        std::error_code ignored;
        std::filesystem::remove(staging, ignored);
        return false;
    }
}

} // namespace PulseCore
