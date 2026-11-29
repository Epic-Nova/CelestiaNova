#include "PulseCore.h"
#include "HostTelemetry.h"

#include "Core/ExtensionRegistry.h"
#include "Core/NovaLog.h"
#include "ExtensionSpecific/ISignalCoreSurfaces.h"

#include <cstdlib>
#include <ctime>
#include <filesystem>
#include <iomanip>
#include <optional>
#include <sstream>

#ifdef _WIN32
#  include <windows.h>
#else
#  include <fcntl.h>
#  include <sys/file.h>
#  include <unistd.h>
#endif

namespace {
using namespace std::chrono;
using PulseCore::TelemetryTime;
namespace fs = std::filesystem;

constexpr auto SampleInterval = seconds(5);
constexpr auto SaveInterval = seconds(30);
constexpr auto FreshnessLimit = seconds(20);

TelemetryTime ObservationTime() {
    return time_point_cast<milliseconds>(system_clock::now());
}

std::string FormatUtc(TelemetryTime timestamp) {
    const auto time = system_clock::to_time_t(timestamp);
    std::tm utc{};
#ifdef _WIN32
    if (gmtime_s(&utc, &time) != 0) return {};
#else
    if (!gmtime_r(&time, &utc)) return {};
#endif
    std::ostringstream output;
    output << std::put_time(&utc, "%Y-%m-%dT%H:%M:%SZ");
    return output.str();
}

fs::path RuntimeDirectory() {
    if (const auto* configured = std::getenv("CELESTIA_RUNTIME_ROOT"); configured && *configured) {
        const fs::path directory(configured);
        if (directory.is_absolute()) return directory;
    }
    return fs::current_path() / "Runtime";
}

// The OS releases the writer lock if the service is terminated during a save.
class SnapshotWriter {
public:
    explicit SnapshotWriter(const fs::path& directory) {
        std::error_code error;
        fs::create_directories(directory, error);
        if (error) return;
        const auto lock = directory / "writer.lock";
#ifdef _WIN32
        handle_ = CreateFileW(lock.c_str(), GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ,
            nullptr, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
#else
        descriptor_ = open(lock.c_str(), O_RDWR | O_CREAT | O_CLOEXEC | O_NOFOLLOW, 0600);
        if (descriptor_ >= 0 && flock(descriptor_, LOCK_EX | LOCK_NB) != 0) {
            close(descriptor_);
            descriptor_ = -1;
        }
#endif
    }

    ~SnapshotWriter() {
#ifdef _WIN32
        if (Locked()) CloseHandle(handle_);
#else
        if (Locked()) close(descriptor_);
#endif
    }

    SnapshotWriter(const SnapshotWriter&) = delete;
    SnapshotWriter& operator=(const SnapshotWriter&) = delete;

    bool Locked() const {
#ifdef _WIN32
        return handle_ != INVALID_HANDLE_VALUE;
#else
        return descriptor_ >= 0;
#endif
    }

private:
#ifdef _WIN32
    HANDLE handle_ = INVALID_HANDLE_VALUE;
#else
    int descriptor_ = -1;
#endif
};

void PublishHealthTransition(Core::ISignalNotificationBus& signals, bool ready, TelemetryTime timestamp) {
    Core::SignalNotification event;
    event.Channel = "telemetry.health";
    event.SourceExtensionId = "pulsecore";
    event.Code = ready ? "telemetry.recovered" : "telemetry.degraded";
    event.Title = ready ? "Telemetry recovered" : "Telemetry degraded";
    event.Message = ready ? "Host samples and local retention are available."
                          : "PulseCore cannot record a complete host sample or persist its local snapshot.";
    event.Severity = ready ? Core::SignalNotificationSeverity::Success : Core::SignalNotificationSeverity::Warning;
    event.CreatedAtUtc = FormatUtc(timestamp);
    signals.PublishSignalNotification(event);
}
} // namespace

PulseCoreModule::PulseCoreModule() = default;
PulseCoreModule::~PulseCoreModule() { ShutdownModule(); }

void PulseCoreModule::StartupModule() {
    std::lock_guard<std::mutex> lock(mutex_);
    if (running_) return;
    auto* signals = dynamic_cast<Core::ISignalNotificationBus*>(
        Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("signalcore"));
    running_ = true;
    accepting_ = false;
    collectorFailed_ = false;
    warming_ = true;
    hostComplete_ = false;
    persistenceReady_ = false;
    lastObservation_ = {};
    lastCollection_ = {};
    worker_ = std::thread([this, signals] {
        try {
            CollectTelemetry(signals);
        } catch (...) {
            {
                std::lock_guard<std::mutex> lock(mutex_);
                accepting_ = false;
                collectorFailed_ = true;
                hostComplete_ = false;
                persistenceReady_ = false;
            }
            NOVA_LOG("[PulseCore] Telemetry collection stopped unexpectedly.", LogType::Error);
        }
    });
}

void PulseCoreModule::ShutdownModule() {
    {
        std::lock_guard<std::mutex> lock(mutex_);
        running_ = false;
        accepting_ = false;
    }
    wake_.notify_all();
    if (worker_.joinable()) worker_.join();
}

void PulseCoreModule::CollectTelemetry(Core::ISignalNotificationBus* signals) {
    const auto runtime = RuntimeDirectory();
    const auto directory = runtime / "telemetry" / "pulsecore";
    const auto snapshot = directory / "samples-v1.json";
    const SnapshotWriter writer(directory);
    const bool canPersist = writer.Locked() && store_.Restore(snapshot, ObservationTime());
    bool persistenceReady = canPersist;

    {
        std::lock_guard<std::mutex> lock(mutex_);
        if (!running_) return;
        accepting_ = true;
    }
    auto nextSave = steady_clock::now();
    std::optional<bool> previousHealth;
    PulseCore::HostTelemetry host;
    bool warmedUp = false;
    for (;;) {
        const auto now = ObservationTime();
        const auto measuredAt = steady_clock::now();
        std::error_code diskError;
        const auto disk = fs::is_directory(runtime, diskError) ? runtime : fs::path(".");
        const auto batch = host.Collect(disk, now);
        bool complete = batch.Complete;
        bool recorded = false;
        for (const auto& sample : batch.Samples) {
            if (store_.Add(sample, now) == PulseCore::IngestResult::Accepted) recorded = true;
            else complete = false;
        }
        if (canPersist && measuredAt >= nextSave) {
            persistenceReady = store_.Save(snapshot, now);
            nextSave = measuredAt + SaveInterval;
        }

        const bool healthy = complete && persistenceReady;
        {
            std::lock_guard<std::mutex> lock(mutex_);
            hostComplete_ = complete;
            warming_ = !warmedUp;
            persistenceReady_ = persistenceReady;
            lastCollection_ = measuredAt;
            if (recorded) lastObservation_ = now;
        }
        if (warmedUp && signals && ((previousHealth && *previousHealth != healthy) || (!previousHealth && !healthy))) {
            PublishHealthTransition(*signals, healthy, now);
        }
        if (warmedUp || healthy) previousHealth = healthy;
        warmedUp = true;

        std::unique_lock<std::mutex> lock(mutex_);
        if (wake_.wait_until(lock, measuredAt + SampleInterval, [this] { return !running_; })) break;
    }
    if (canPersist) store_.Save(snapshot, ObservationTime());
}

PulseCore::IngestResult PulseCoreModule::IngestTelemetry(const PulseCore::TelemetrySample& sample) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (!accepting_) return PulseCore::IngestResult::Unavailable;
    if (sample.SourceId == PulseCore::HostSource) return PulseCore::IngestResult::InvalidSample;
    return store_.Add(sample, ObservationTime());
}

std::vector<PulseCore::TelemetryStream> PulseCoreModule::ListTelemetryStreams() const {
    return store_.Streams(ObservationTime());
}

std::vector<PulseCore::TelemetrySample> PulseCoreModule::QueryTelemetry(
    const std::string& sourceId, const std::string& metricId,
    TelemetryTime since, std::size_t limit) const {
    return store_.Query(sourceId, metricId, since, limit, ObservationTime());
}

Core::NovaCapabilityDescriptor PulseCoreModule::GetCapabilityDescriptor() const {
    Core::NovaCapabilityDescriptor descriptor;
    descriptor.providerId = "pulsecore";
    descriptor.displayName = "PulseCore";
    descriptor.description = "In-process telemetry ingestion, host observations and bounded local retention.";
    descriptor.serviceCapabilities = {"telemetry.ingest", "telemetry.query", "telemetry.streams.list"};
    descriptor.telemetryStreams = {"cpu.utilization", "memory.capacity", "memory.used",
        "filesystem.capacity", "filesystem.used", "network.received", "network.sent"};
    return descriptor;
}

Core::NovaHealthSnapshot PulseCoreModule::GetHealthSnapshot() const {
    std::lock_guard<std::mutex> lock(mutex_);
    if (!running_) return {"unknown", "Telemetry collection is inactive.", {}};
    const auto timestamp = lastObservation_ == TelemetryTime{} ? std::string{} : FormatUtc(lastObservation_);
    if (collectorFailed_) return {"degraded", "The telemetry collector stopped. Check the PulseCore log.", timestamp};
    if (!accepting_ && lastCollection_ == steady_clock::time_point{}) {
        return {"unknown", "Telemetry collection is starting.", {}};
    }
    if (!accepting_ || steady_clock::now() - lastCollection_ > FreshnessLimit) {
        return {"degraded", "Host telemetry is stale. Check the PulseCore collector.", timestamp};
    }
    if (!persistenceReady_) {
        return {"degraded", "Local retention is unavailable. Check the runtime directory and snapshot writer.", timestamp};
    }
    if (warming_) return {"unknown", "Host CPU sampling is warming up.", timestamp};
    if (!hostComplete_) {
        return {"degraded", "Host sampling is incomplete. Check runtime access to system counters.", timestamp};
    }
    return {"healthy", "Host telemetry is current and local retention is available.", timestamp};
}

NOVA_DECLARE_MODULE_FACTORY(NOVA_EXPORT, PulseCoreModule)
