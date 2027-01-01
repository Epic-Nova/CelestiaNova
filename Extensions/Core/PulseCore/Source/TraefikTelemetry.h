#pragma once

#include "IPulseTelemetryProvider.h"

#include <deque>
#include <map>
#include <string_view>

namespace PulseCore {

// One explicitly selected Traefik entry point. Never combine router, service
// and entry-point counters: they describe different hops of the same request.
class TraefikTelemetry {
public:
    using Clock = std::chrono::steady_clock;
    enum class State { Unavailable, Warming, Observed, WaitingForTraffic };

    explicit TraefikTelemetry(std::string entrypoint);
    std::vector<TelemetrySample> Observe(std::string_view exposition, TelemetryTime at,
                                         Clock::time_point tick);

private:
    struct Counters {
        double requests = 0, client = 0, server = 0, seconds = 0;
        std::map<double, double> buckets;
    };
    struct Reading {
        double started = 0;
        Clock::time_point tick;
        Counters total;
        std::map<std::string, double> series;
    };
    Reading Parse(std::string_view text, Clock::time_point tick) const;
    std::string entrypoint_;
    std::deque<Reading> history_;
};

} // namespace PulseCore
