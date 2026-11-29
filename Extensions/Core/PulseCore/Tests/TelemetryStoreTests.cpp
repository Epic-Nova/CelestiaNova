#include "HostTelemetry.h"
#include "TelemetryStore.h"

#include <algorithm>
#include <atomic>
#include <fstream>
#include <iostream>
#include <limits>
#include <stdexcept>
#include <thread>

namespace {
using namespace PulseCore;
using namespace std::chrono;

const TelemetryTime Now{hours(1'000)};

void Require(bool condition, const char* message) {
    if (!condition) throw std::runtime_error(message);
}

void NormalizesAndValidatesSamples() {
    TelemetryStore store;
    Require(store.Add({"app", "latency", MetricUnit::Milliseconds, 125, Now}, Now) == IngestResult::Accepted,
        "valid duration did not ingest");
    Require(store.Add({"app", "latency", MetricUnit::Seconds, 1, Now - milliseconds(10)}, Now) == IngestResult::Accepted,
        "late sample within the window did not ingest");
    Require(store.Add({"app", "latency", MetricUnit::Count, 1, Now + milliseconds(1)}, Now) == IngestResult::ConflictingUnit,
        "series changed canonical units");
    Require(store.Add({"app", "latency", MetricUnit::Seconds, 1, Now}, Now) == IngestResult::DuplicateTimestamp,
        "duplicate replaced an observation");
    Require(store.Add({"app", "utilization", MetricUnit::Percent, 101, Now}, Now) == IngestResult::InvalidSample,
        "out-of-range utilization was accepted");
    Require(store.Add({"app", "utilization", MetricUnit::Ratio, std::numeric_limits<double>::quiet_NaN(), Now}, Now)
        == IngestResult::InvalidSample, "non-finite sample was accepted");
    Require(store.Add({"app with spaces", "latency", MetricUnit::Seconds, 1, Now}, Now) == IngestResult::InvalidSample,
        "unchecked identifier was accepted");
    Require(store.Add({"app", "latency", MetricUnit::Seconds, 1, Now + seconds(6)}, Now) == IngestResult::OutsideRetention,
        "future sample was accepted");
    Require(store.Add({"app", "latency", MetricUnit::Seconds, 1, Now - hours(25)}, Now) == IngestResult::OutsideRetention,
        "expired sample was accepted");
    const auto samples = store.Query("app", "latency", Now - seconds(1), 10, Now);
    Require(samples.size() == 2 && samples.front().Value == 1 && samples.back().Value == 0.125,
        "query order or canonical duration invalid");
}

void RetentionAndConcurrentAdmissionStayBounded() {
    TelemetryStore store;
    std::atomic<std::size_t> accepted{0};
    std::vector<std::thread> writers;
    for (int worker = 0; worker < 4; ++worker) {
        writers.emplace_back([&store, &accepted, worker] {
            for (int index = 0; index < 40; ++index) {
                const auto result = store.Add({"app", "count." + std::to_string(worker * 40 + index),
                    MetricUnit::Count, 1, Now}, Now);
                if (result == IngestResult::Accepted) ++accepted;
            }
        });
    }
    for (auto& writer : writers) writer.join();
    Require(accepted == TelemetryStore::MaxStreams, "concurrent producers exceeded the stream bound");
    const auto later = Now + hours(25);
    Require(store.Streams(later).empty(), "expired streams were listed");
    for (std::size_t index = 0; index < 160; ++index) {
        Require(store.Add({"app", "recent", MetricUnit::Count, static_cast<double>(index), later + milliseconds(index)}, later)
            == IngestResult::Accepted, "expired streams did not free capacity");
    }
    const auto samples = store.Query("app", "recent", later, 10'000, later);
    Require(samples.size() == TelemetryStore::MaxSamplesPerStream && samples.front().Value == 40 && samples.back().Value == 159,
        "per-stream retention changed");
    Require(store.Query("app", "recent", later, 2, later).front().Value == 158,
        "query limit did not retain latest samples");
}

void SnapshotsRoundTripAndMalformedInputDoesNotReplaceState(const std::filesystem::path& workingDirectory) {
    const auto path = workingDirectory / "samples-v1.json";
    TelemetryStore store;
    Require(store.Add({"app", "memory", MetricUnit::Mebibytes, 2, Now}, Now) == IngestResult::Accepted,
        "memory measurement was rejected");
    Require(store.Save(path, Now), "initial atomic snapshot failed");
    Require(store.Save(path, Now), "atomic snapshot replacement failed");
    TelemetryStore restored;
    Require(restored.Restore(path, Now), "snapshot was not restorable");
    const auto samples = restored.Query("app", "memory", Now, 2, Now);
    Require(samples.size() == 1 && samples.front().Value == 2 * 1024 * 1024 && samples.front().Unit == MetricUnit::Bytes,
        "persisted stream was not normalized");
    std::ofstream(path) << R"({"version":1,"streams":[["app","memory","bytes",[[1,"invalid"]]]]})";
    Require(!restored.Restore(path, Now), "malformed snapshot was accepted");
    Require(restored.Streams(Now).size() == 1, "malformed snapshot cleared the active data");
}

void HostSamplingProducesMeasuredValues(const std::filesystem::path& workingDirectory) {
    Require(CpuRatio({100, 80}, {200, 120}) == 0.6, "CPU utilization used the wrong delta");
    Require(!CpuRatio({100, 80}, {80, 60}), "counter reset became a valid utilization");
    Require(!CpuRatio({100, 80}, {110, 100}), "invalid counter delta was accepted");

    HostTelemetry sampler;
    const auto first = sampler.Collect(workingDirectory, Now);
    Require(std::any_of(first.Samples.begin(), first.Samples.end(), [](const auto& sample) {
        return sample.SourceId == HostSource && sample.MetricId == "filesystem.capacity" && sample.Value > 0;
    }), "real filesystem capacity was not observed");
    Require(std::none_of(first.Samples.begin(), first.Samples.end(), [](const auto& sample) {
        return sample.MetricId == "cpu.utilization";
    }), "first CPU reading fabricated a utilization");
}
} // namespace

int main(int argc, char** argv) {
    try {
        if (argc != 2) throw std::runtime_error("Missing test workspace");
        const std::filesystem::path workspace(argv[1]);
        NormalizesAndValidatesSamples();
        RetentionAndConcurrentAdmissionStayBounded();
        SnapshotsRoundTripAndMalformedInputDoesNotReplaceState(workspace);
        HostSamplingProducesMeasuredValues(workspace);
        std::cout << "PulseCore telemetry regression tests passed.\n";
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
