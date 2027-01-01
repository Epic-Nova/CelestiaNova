#include "TraefikTelemetry.h"
#include "TelemetryStore.h"

#include <chrono>
#include <iostream>
#include <stdexcept>

using namespace PulseCore;
using namespace std::chrono;

static void check(bool valid) {
    if (!valid) throw std::runtime_error("invalid traffic window");
}

static std::string counters(std::string code, int n, int fast, std::string entry = "gateway") {
    const std::string labels = "{method=\"GET\",code=\"" + code + "\",entrypoint=\"" + entry +
                               "\",protocol=\"http\"";
    const std::string duration = "traefik_entrypoint_request_duration_seconds_";
    return "traefik_entrypoint_requests_total" + labels + "} " + std::to_string(n) + "\n" +
        duration + "count" + labels + "} " + std::to_string(n) + "\n" +
        duration + "sum" + labels + "} " + std::to_string(n * .02) + "\n" +
        duration + "bucket" + labels + ",le=\"0.1\"} " + std::to_string(fast) + "\n" +
        duration + "bucket" + labels + ",le=\"+Inf\"} " + std::to_string(n) + "\n";
}

int main() {
    TraefikTelemetry reader("gateway");
    TelemetryStore store;
    TelemetryTime at{};
    TraefikTelemetry::Clock::time_point tick{};
    auto observe = [&](std::string text, int elapsed = 15) {
        tick += seconds(elapsed);
        at += seconds(elapsed);
        std::map<std::string, double> result;
        for (auto sample : reader.Observe(text, at, tick)) {
            check(sample.ObservedAt == at && sample.SourceId == "traefik.gateway");
            check(store.Add(sample, at) == IngestResult::Accepted);
            result.emplace(sample.MetricId, sample.Value);
        }
        return result;
    };
    const std::string header = "process_start_time_seconds 1.567e+09\ntraefik_config_reloads_total 1\n";
    const std::string other = "traefik_service_requests_total{code=\"200\"} 7000\n";
    check(observe(header).at("state") == 3);
    const auto traffic = header + other + counters("200", 17, 17) + counters("404", 2, 2)
                       + counters("502", 1, 0) + counters("200", 900, 0, "probe");
    auto busy = traffic;
    const auto request = busy.find("} 17\n");
    busy.replace(request, 5, "} 18\n");
    auto data = observe(busy);
    check(data.at("requests") == 20 && data.at("window") == 15 && data.at("state") == 2);
    check(data.at("http.4xx") == 2 && data.at("http.5xx") == 1 && data.at("duration.p95.upper") == .1);
    check(data.at("duration.mean") > .019 && data.at("duration.mean") < .021);
    for (int i = 0; i < 4; ++i) data = observe(traffic);
    check(data.at("requests") == 0 && data.at("window") == 60 && !data.count("duration.mean"));
    data = observe(traffic + counters("503", 1, 0));
    check(data.at("duration.p95.above") == .1 && !data.count("duration.p95.upper"));
    // The total increased but a series disappeared. Never turn reset counters into rates.
    data = observe(header + counters("200", 100, 100));
    check(data.at("state") == 1 && !data.count("requests"));
    const auto restarted = "process_start_time_seconds 1768000000\ntraefik_config_reloads_total 1\n" +
                           counters("200", 115, 115);
    check(observe(restarted).at("state") == 1);
    check(observe(restarted, 31).at("state") == 1);
    for (const auto& bad : {header + counters("200", 1, 2), traffic + counters("404", 2, 2),
                            traffic.substr(0, traffic.size() - 3), std::string("invalid\n"),
                            header + "traefik_entrypoint_requests_total{bad} NaN\n", std::string()}) {
        data = observe(bad);
        check(data.at("state") == 0 && data.size() == 1);
    }
    check(observe(traffic).at("state") == 1);
    std::cout << "PulseCore Traefik windows passed.\n";
}
