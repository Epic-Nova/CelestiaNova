#include "AstraLogCore.h"

#include "Core/ProgressTracker.h"

#include <algorithm>
#include <chrono>
#include <cstdlib>
#include <ctime>
#include <limits>
#include <string_view>
#include <utility>

#ifndef _WIN32
#include <cerrno>
#include <fcntl.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

namespace {
constexpr auto ExtensionId = "astralogcore";

std::string UtcNow() {
    const auto timestamp = std::chrono::system_clock::to_time_t(std::chrono::system_clock::now());
    std::tm utc{};
#ifdef _WIN32
    if (gmtime_s(&utc, &timestamp) != 0) return {};
#else
    if (!gmtime_r(&timestamp, &utc)) return {};
#endif
    char formatted[32];
    const auto size = std::strftime(formatted, sizeof(formatted), "%Y-%m-%dT%H:%M:%SZ", &utc);
    return {formatted, size};
}

const char* NormalizeSeverity(std::string_view severity) {
    if (severity == "Log") return "Log";
    if (severity == "Debug") return "Debug";
    if (severity == "Warning") return "Warning";
    if (severity == "Error") return "Error";
    if (severity == "Fatal" || severity == "FatalError") return "Fatal";
    if (severity == "Assert") return "Assert";
    return nullptr;
}

const char* NovaLogSeverity(Core::LogType severity) {
    switch (severity) {
        case Core::LogType::Log: return "Log";
        case Core::LogType::Debug: return "Debug";
        case Core::LogType::Warning: return "Warning";
        case Core::LogType::Error: return "Error";
        case Core::LogType::FatalError: return "Fatal";
        case Core::LogType::Assert: return "Assert";
    }
    return nullptr;
}

void Advance(std::uint64_t& counter) {
    if (counter != std::numeric_limits<std::uint64_t>::max()) ++counter;
}

#ifndef _WIN32
class Descriptor {
public:
    explicit Descriptor(int value) : value_(value) {}
    ~Descriptor() { if (value_ >= 0) close(value_); }
    Descriptor(const Descriptor&) = delete;
    Descriptor& operator=(const Descriptor&) = delete;
    int Get() const { return value_; }

private:
    int value_;
};

bool IsPrivateOwned(const struct stat& status, mode_t type, mode_t mode) {
    return (status.st_mode & S_IFMT) == type && (status.st_mode & 07777) == mode &&
        status.st_uid == geteuid();
}

bool WriteAll(int descriptor, std::string_view data) {
    while (!data.empty()) {
        const auto written = write(descriptor, data.data(), data.size());
        if (written < 0 && errno == EINTR) continue;
        if (written <= 0) return false;
        data.remove_prefix(static_cast<std::size_t>(written));
    }
    return true;
}

bool Sync(int descriptor) {
    int result;
    do {
        result = fsync(descriptor);
    } while (result < 0 && errno == EINTR);
    return result == 0;
}

std::string BuildSnapshot(const std::vector<AstraLog::FLogEntry>& entries) {
    std::string snapshot;
    snapshot.reserve(entries.size() * 192);
    // These fields contain only canonical severities, fixed labels and internal UTC timestamps.
    for (const auto& entry : entries) {
        snapshot += "{\"schema_version\":1,\"timestamp_utc\":\"" + entry.CreatedAtUtc +
            "\",\"severity\":\"" + entry.Severity + "\",\"source_instance\":\"" + entry.SourceInstanceId +
            "\",\"source_extension\":\"" + entry.SourceExtensionId + "\",\"message\":\"" + entry.Message + "\"}\n";
    }
    return snapshot;
}

bool CheckSnapshotFile(int directory, const char* name, bool clearPending) {
    struct stat status {};
    if (fstatat(directory, name, &status, AT_SYMLINK_NOFOLLOW) != 0) return errno == ENOENT;
    return IsPrivateOwned(status, S_IFREG, 0600) && status.st_nlink == 1 &&
        (!clearPending || unlinkat(directory, name, 0) == 0);
}

bool PersistSnapshot(const std::string& path, const std::vector<AstraLog::FLogEntry>& entries) {
    constexpr auto Destination = "astralog.jsonl";
    constexpr auto Pending = ".astralog.tmp";
    const Descriptor directory(open(path.c_str(), O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC));
    struct stat status {};
    if (directory.Get() < 0 || fstat(directory.Get(), &status) != 0 || !IsPrivateOwned(status, S_IFDIR, 0700) ||
        flock(directory.Get(), LOCK_EX | LOCK_NB) != 0 || !CheckSnapshotFile(directory.Get(), Destination, false) ||
        !CheckSnapshotFile(directory.Get(), Pending, true)) {
        return false;
    }

    const auto snapshot = BuildSnapshot(entries);
    const Descriptor staging(openat(directory.Get(), Pending,
        O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600));
    if (staging.Get() < 0) return false;

    const bool published = fchmod(staging.Get(), 0600) == 0 && WriteAll(staging.Get(), snapshot) &&
        Sync(staging.Get()) && renameat(directory.Get(), Pending, directory.Get(), Destination) == 0;
    if (!published) {
        unlinkat(directory.Get(), Pending, 0);
        return false;
    }
    return Sync(directory.Get());
}
#endif
} // namespace

AstraLogCoreModule::AstraLogCoreModule() = default;
AstraLogCoreModule::~AstraLogCoreModule() {
    Core::NovaLogMetadata::Detach(this);
}

void AstraLogCoreModule::StartupModule() {
    std::lock_guard<std::mutex> lifecycle(LifecycleMutex_);
    {
        std::lock_guard<std::mutex> state(Mutex_);
        if (Running_) return;
        const auto* configured = std::getenv("CELESTIA_ASTRALOG_DIRECTORY");
        SinkDirectory_.clear();
        Sink_ = LocalSink::Disabled;
        if (configured && *configured) {
#ifdef _WIN32
            Sink_ = LocalSink::Unsupported;
#else
            const std::string_view directory(configured);
            if (directory.size() < 4096 && directory.front() == '/') {
                SinkDirectory_ = directory;
                while (SinkDirectory_.size() > 1 && SinkDirectory_.back() == '/') SinkDirectory_.pop_back();
                Sink_ = LocalSink::Pending;
            } else {
                Sink_ = LocalSink::Failed;
            }
#endif
        }
        Running_ = true;
        AddRecordLocked({"local", ExtensionId, UtcNow(), "Log", "collector started", false});
    }

    // Never hold the collector state lock while registering or detaching an observer.
    const bool attached = Core::NovaLogMetadata::Attach(this, [](void* context, Core::LogType severity) {
        static_cast<AstraLogCoreModule*>(context)->CollectNovaLogSeverity(severity);
    });
    std::lock_guard<std::mutex> state(Mutex_);
    MetadataAttached_ = attached;
}

void AstraLogCoreModule::ShutdownModule() {
    std::lock_guard<std::mutex> lifecycle(LifecycleMutex_);
    Core::NovaLogMetadata::Detach(this);
    {
        std::lock_guard<std::mutex> state(Mutex_);
        if (!Running_) return;
        MetadataAttached_ = false;
        Running_ = false;
        AddRecordLocked({"local", ExtensionId, UtcNow(), "Log", "collector stopped", false});
    }
    FlushLocalSnapshotLocked();
}

void AstraLogCoreModule::IngestLogEntry(const AstraLog::FLogEntry& entry) {
    const auto* severity = entry.IsRemote ? nullptr : NormalizeSeverity(entry.Severity);
    std::lock_guard<std::mutex> state(Mutex_);
    if (!Running_) return;
    if (!severity) {
        Advance(Rejected_);
        return;
    }
    AddRecordLocked({"local", "local-extension", UtcNow(), severity, "[redacted]", false});
}

void AstraLogCoreModule::CollectNovaLogSeverity(Core::LogType severity) {
    const auto* normalized = NovaLogSeverity(severity);
    if (!normalized) return;
    std::lock_guard<std::mutex> state(Mutex_);
    if (!Running_) return;
    AddRecordLocked({"local", "nova-log", UtcNow(), normalized, "[redacted]", false});
}

void AstraLogCoreModule::AddRecordLocked(AstraLog::FLogEntry entry) {
    Buffer_.push_back(std::move(entry));
    UpdatedAtUtc_ = Buffer_.back().CreatedAtUtc;
    if (Buffer_.size() > kMaxBufferedEntries) {
        Buffer_.pop_front();
        Advance(Evicted_);
    }
}

std::vector<AstraLog::FLogEntry> AstraLogCoreModule::GetRecentEntries(std::size_t maxEntries) const {
    std::lock_guard<std::mutex> state(Mutex_);
    const auto count = std::min(maxEntries, Buffer_.size());
    return {Buffer_.end() - static_cast<std::ptrdiff_t>(count), Buffer_.end()};
}

bool AstraLogCoreModule::IsAuthoritative() const {
    return false;
}

bool AstraLogCoreModule::ReadCanvasLiveField(const std::string& key, std::string& value) const {
    if (key == "astralog.local.recent") {
        const auto entries = GetRecentEntries(kMaxCanvasEntries);
        value.clear();
        for (auto entry = entries.rbegin(); entry != entries.rend(); ++entry) {
            if (!value.empty()) value += '\n';
            value += entry->CreatedAtUtc + " | " + entry->Severity + " | " + entry->SourceExtensionId;
        }
        if (value.empty()) value = "No local records.";
        return true;
    }
    if (key != "astralog.local.status") {
        return false;
    }

    std::lock_guard<std::mutex> state(Mutex_);
    const auto health = GetHealthSnapshotLocked();
    value = health.status + " | " + health.summary;
    if (!Buffer_.empty()) {
        const auto& latest = Buffer_.back();
        value += " Latest record " + latest.CreatedAtUtc + " (" + latest.Severity + ").";
    }
    return true;
}

Core::CanvasMenuActionResult AstraLogCoreModule::OnMenuAction(const Core::CanvasMenuActionRequest& request) {
    Core::CanvasMenuActionResult result;
    if (request.ActionId != "astralog.local.flush") {
        result.Success = false;
        result.ErrorMessage = "Unknown log collector action.";
        return result;
    }

    result.Success = FlushLocalSnapshot();
    if (!result.Success) {
        result.ErrorMessage = "Local snapshot unavailable. Check the configured private Linux directory.";
    }
    return result;
}

bool AstraLogCoreModule::FlushLocalSnapshot() {
    std::lock_guard<std::mutex> lifecycle(LifecycleMutex_);
    return FlushLocalSnapshotLocked();
}

bool AstraLogCoreModule::FlushLocalSnapshotLocked() {
#ifdef _WIN32
    return false;
#else
    if (SinkDirectory_.empty()) return false;
    const bool saved = PersistSnapshot(SinkDirectory_, GetRecentEntries(kMaxBufferedEntries));
    std::lock_guard<std::mutex> state(Mutex_);
    Sink_ = saved ? LocalSink::Ready : LocalSink::Failed;
    UpdatedAtUtc_ = UtcNow();
    return saved;
#endif
}

std::vector<Core::FExtensionCliArgDescriptor> AstraLogCoreModule::GetCliArgDescriptors() const {
    return {{"astralog-flush", "Save a redacted local AstraLogCore snapshot to its configured private directory.", false}};
}

void AstraLogCoreModule::ApplyCliArgs(const std::vector<Core::FExtensionCliArg>& args) {
    for (const auto& arg : args) {
        if (arg.Flag != "astralog-flush") continue;
        const bool saved = FlushLocalSnapshot();
        Core::ProgressTracker::Publish({
            "astralog", ExtensionId, saved ? "Redacted local snapshot saved." :
                "Local snapshot unavailable. Check the configured private Linux directory.",
            100, false, !saved});
    }
}

Core::NovaCapabilityDescriptor AstraLogCoreModule::GetCapabilityDescriptor() const {
    Core::NovaCapabilityDescriptor descriptor;
    descriptor.providerId = ExtensionId;
    descriptor.displayName = "AstraLogCore";
    descriptor.description = "Bounded local collection of redacted operational log records.";
    descriptor.serviceCapabilities = {"astralog.local.collect"};
#ifndef _WIN32
    descriptor.serviceCapabilities.push_back("astralog.local.snapshot");
#endif
    return descriptor;
}

Core::NovaHealthSnapshot AstraLogCoreModule::GetHealthSnapshot() const {
    std::lock_guard<std::mutex> state(Mutex_);
    return GetHealthSnapshotLocked();
}

Core::NovaHealthSnapshot AstraLogCoreModule::GetHealthSnapshotLocked() const {
    if (UpdatedAtUtc_.empty()) return {"unknown", "Local collector has not started.", {}};
    std::string summary = Running_ ? "Local collector running." : "Local collector stopped.";
    summary += " Buffered " + std::to_string(Buffer_.size()) + ", evicted " + std::to_string(Evicted_) +
        ", rejected " + std::to_string(Rejected_) + ".";
    if (Running_) {
        summary += MetadataAttached_ ? " NovaLog metadata attached." : " NovaLog metadata unavailable.";
    }
    switch (Sink_) {
        case LocalSink::Disabled: summary += " Local snapshot disabled."; break;
        case LocalSink::Pending: summary += " Local snapshot awaiting first flush."; break;
        case LocalSink::Ready: summary += " Last local snapshot succeeded."; break;
        case LocalSink::Failed: summary += " Local snapshot failed."; break;
        case LocalSink::Unsupported: summary += " Local snapshot requires Linux."; break;
    }
    const bool sinkUnavailable = Sink_ == LocalSink::Failed || Sink_ == LocalSink::Unsupported;
    const bool degraded = sinkUnavailable || !MetadataAttached_;
    return {!Running_ ? "unknown" : (degraded ? "degraded" : "healthy"), summary, UpdatedAtUtc_};
}

NOVA_DECLARE_MODULE_FACTORY(ASTRALOGCORE_API, AstraLogCoreModule)
