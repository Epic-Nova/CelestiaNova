#include "TraefikTelemetry.h"

#include <algorithm>
#include <cmath>
#include <limits>
#include <stdexcept>
#include <utility>

namespace PulseCore {
namespace {
using namespace std::chrono;
using Labels = std::map<std::string, std::string>;
constexpr double Infinity = std::numeric_limits<double>::infinity();

void Check(bool valid) {
    if (!valid) throw std::invalid_argument("Incomplete Traefik sample");
}

double Number(std::string_view text, bool integer = false) {
    Check(!text.empty() && text.size() < 48 && text.find_first_not_of("0123456789.eE+-") == text.npos);
    size_t used = 0;
    const auto value = std::stod(std::string(text), &used);
    Check(used == text.size() && std::isfinite(value) && value >= 0 && value <= 9007199254740991.0);
    if (integer) Check(value == std::floor(value));
    return value;
}

// Only the standard, bounded Traefik labels. No custom header labels, paths,
// exemplars or free-form strings enter telemetry or logs.
Labels ReadLabels(std::string_view input) {
    Labels fields;
    while (!input.empty()) {
        const auto sep = input.find("=\"");
        Check(sep != input.npos);
        const std::string name(input.substr(0, sep));
        input.remove_prefix(sep + 2);
        const auto end = input.find('"');
        Check(end > 0 && end <= 80 && fields.size() < 5);
        const auto value = input.substr(0, end);
        Check(value.find_first_of("\\,|") == value.npos);
        Check(fields.emplace(name, std::string(value)).second);
        input.remove_prefix(end + 1);
        if (!input.empty()) {
            Check(input.front() == ',' && input.size() > 1);
            input.remove_prefix(1);
        }
    }
    return fields;
}
} // namespace

TraefikTelemetry::TraefikTelemetry(std::string entrypoint) : entrypoint_(std::move(entrypoint)) {
    Check(!entrypoint_.empty() && entrypoint_.size() <= 40 && entrypoint_ != "probe" &&
          entrypoint_.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789-") == std::string::npos);
}

TraefikTelemetry::Reading TraefikTelemetry::Parse(std::string_view text, Clock::time_point tick) const {
    Check(!text.empty() && text.size() <= 2097152 && text.back() == '\n');
    Reading reading{};
    reading.tick = tick;
    bool configured = false, seesRequests = false;
    struct Histogram {
        double count = -1, sum = -1;
        std::map<double, double> buckets;
    };
    std::map<std::string, Histogram> rows;
    auto& total = reading.total;
    while (!text.empty()) {
        const auto end = text.find('\n');
        const auto line = text.substr(0, end);
        text.remove_prefix(end + 1);
        const auto sep = line.find_first_of(" {");
        const auto name = line.substr(0, sep);
        if (name == "process_start_time_seconds" || name == "traefik_config_reloads_total") {
            Check(sep != line.npos);
            const auto v = Number(line.substr(sep + 1));
            if (name == "process_start_time_seconds") {
                Check(!reading.started);
                reading.started = v;
            } else configured = v > 0;
            continue;
        }
        const bool req = name == "traefik_entrypoint_requests_total";
        const bool sum = name == "traefik_entrypoint_request_duration_seconds_sum";
        const bool count = name == "traefik_entrypoint_request_duration_seconds_count";
        const bool bucket = name == "traefik_entrypoint_request_duration_seconds_bucket";
        if (!req && !sum && !count && !bucket) continue;
        const auto last = line.find("} ");
        Check(sep != line.npos && line[sep] == '{' && last != line.npos && last > sep && last < 512);
        const auto fields = ReadLabels(line.substr(sep + 1, last - sep - 1));
        if (fields.at("entrypoint") != entrypoint_) continue;
        Check(fields.size() == (bucket ? 5 : 4));
        const auto& code = fields.at("code");
        Check(code.size() == 3 && code[0] >= '1' && code[0] <= '5' && code.find_first_not_of("0123456789") == code.npos);
        const auto key = code + "|" + fields.at("method") + "|" + fields.at("protocol");
        const auto value = Number(line.substr(last + 2), !sum);
        // Traefik updates its standalone requests counter separately. Busy
        // scrapes can straddle these updates. Count the completed observations
        // in the histogram so errors, requests and latency share a denominator.
        if (req) {
            seesRequests = seesRequests || value > 0;
            continue;
        }
        auto& row = rows[key];
        Check(rows.size() <= 512 && reading.series.size() < 16384);
        auto series = key + "|" + std::string(name);
        if (bucket) {
            const auto& le = fields.at("le");
            const auto bound = le == "+Inf" ? Infinity : Number(le);
            Check(bound > 0 && (bound <= 3600 || bound == Infinity) &&
                  row.buckets.size() < 64 && row.buckets.emplace(bound, value).second);
            series += "|" + le;
        } else if (sum) row.sum = value;
        else row.count = value;
        Check(reading.series.emplace(series, value).second);
    }
    Check(reading.started > 0 && configured && (!seesRequests || !rows.empty()));
    for (const auto& [key, row] : rows) {
        Check(row.count >= 0 && row.sum >= 0 &&
              row.buckets.size() >= 2 && row.buckets.at(Infinity) == row.count);
        const bool first = total.buckets.empty();
        Check(first || total.buckets.size() == row.buckets.size());
        double last = 0;
        for (auto [bound, value] : row.buckets) {
            Check((first || total.buckets.count(bound)) && value >= last);
            total.buckets[bound] += value;
            last = value;
        }
        total.requests += row.count;
        if (key[0] == '4') total.client += row.count;
        if (key[0] == '5') total.server += row.count;
        total.seconds += row.sum;
    }
    return reading;
}

std::vector<TelemetrySample> TraefikTelemetry::Observe(std::string_view text, TelemetryTime at,
                                                       Clock::time_point tick) {
    std::vector<TelemetrySample> samples;
    auto put = [&](const char* name, double value, MetricUnit unit = MetricUnit::Count) {
        samples.push_back({"traefik." + entrypoint_, name, unit, value, at});
    };
    auto state = [&](State value) { put("state", static_cast<double>(value)); };
    try {
        auto current = Parse(text, tick);
        if (!history_.empty()) {
            const auto& previous = history_.back();
            // Rebase on restart, lost series, counter reset or a missed collection.
            if (current.started != previous.started || tick <= previous.tick ||
                tick - previous.tick > seconds(25) ||
                std::any_of(previous.series.begin(), previous.series.end(), [&](const auto& kv) {
                    const auto it = current.series.find(kv.first);
                    return it == current.series.end() || it->second < kv.second;
                })) history_.clear();
        }
        history_.push_back(std::move(current));
        while (history_.size() > 5) history_.pop_front();
        const auto& now = history_.back().total;
        if (now.buckets.empty()) state(State::WaitingForTraffic);
        else if (history_.size() < 2) state(State::Warming);
        else {
            const auto& old = history_.front().total;
            const auto window = duration<double>(tick - history_.front().tick).count();
            const auto n = now.requests - old.requests;
            state(State::Observed);
            put("window", window, MetricUnit::Seconds);
            put("requests", n);
            put("http.4xx", now.client - old.client);
            put("http.5xx", now.server - old.server);
            if (n > 0) {
                put("duration.mean", (now.seconds - old.seconds) / n, MetricUnit::Seconds);
                double previous = 0, lower = 0;
                bool found = false;
                for (auto [bound, count] : now.buckets) {
                    const auto delta = count - (old.buckets.empty() ? 0 : old.buckets.at(bound));
                    Check(delta >= previous && delta <= n);
                    if (!found && delta >= std::ceil(n * .95)) {
                        if (bound == Infinity) put("duration.p95.above", lower, MetricUnit::Seconds);
                        else put("duration.p95.upper", bound, MetricUnit::Seconds);
                        found = true;
                    }
                    previous = delta;
                    lower = bound;
                }
                Check(found && previous == n);
            }
        }
    } catch (const std::exception&) {
        history_.clear();
        samples.clear();
        state(State::Unavailable);
    }
    return samples;
}
} // namespace PulseCore
