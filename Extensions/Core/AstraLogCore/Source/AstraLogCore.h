#pragma once

#include "Core/ModuleAPI.h"
#include "Core/IExtensionInterface.h"
#include "Core/NovaLogMetadata.h"
#include "ExtensionSpecific/ICanvasLiveFieldProvider.h"
#include "ExtensionSpecific/IExtensionCliProvider.h"
#include "ExtensionSpecific/IMenuActionProvider.h"
#include "ExtensionSpecific/INovaCapabilityProvider.h"

#include <cstdint>
#include <deque>
#include <mutex>
#include <string>
#include <vector>

#ifdef AstraLogCore_EXPORTS
#  define ASTRALOGCORE_API NOVA_EXPORT
#else
#  define ASTRALOGCORE_API NOVA_IMPORT
#endif

namespace AstraLog {

/**
 * Input to the local collector, or a redacted record returned by it.
 */
struct FLogEntry {
    // Source identifiers and timestamps are replaced with collector metadata.
    std::string SourceInstanceId;
    std::string SourceExtensionId;
    std::string CreatedAtUtc;
    std::string Severity;
    // The collector replaces the caller's message with a fixed marker.
    std::string Message;
    // Remote records are rejected by the local collector.
    bool IsRemote = false;
};

} // namespace AstraLog

class ASTRALOGCORE_API AstraLogCoreModule : public IExtensionInterface,
                                          public Core::ICanvasLiveFieldProvider,
                                          public Core::IExtensionCliProvider,
                                          public Core::IMenuActionProvider,
                                          public Core::INovaCapabilityProvider {
public:
    AstraLogCoreModule();
    ~AstraLogCoreModule() override;

    void StartupModule() override;
    void ShutdownModule() override;

    // Explicit in-process input for installed extensions. Only local severity is retained.
    void IngestLogEntry(const AstraLog::FLogEntry& entry);

    // Retrieve the latest records in chronological order.
    std::vector<AstraLog::FLogEntry> GetRecentEntries(std::size_t maxEntries = 128) const;

    // Central publishing requires an authenticated authority contract.
    bool IsAuthoritative() const;
    bool ReadCanvasLiveField(const std::string& key, std::string& value) const override;
    Core::CanvasMenuActionResult OnMenuAction(const Core::CanvasMenuActionRequest& request) override;

    std::vector<Core::FExtensionCliArgDescriptor> GetCliArgDescriptors() const override;
    void ApplyCliArgs(const std::vector<Core::FExtensionCliArg>& args) override;
    Core::NovaCapabilityDescriptor GetCapabilityDescriptor() const override;
    Core::NovaHealthSnapshot GetHealthSnapshot() const override;

private:
    static constexpr std::size_t kMaxBufferedEntries = 4096;
    static constexpr std::size_t kMaxCanvasEntries = 10;
    enum class LocalSink { Disabled, Pending, Ready, Failed, Unsupported };

    void AddRecordLocked(AstraLog::FLogEntry entry);
    void CollectNovaLogSeverity(Core::LogType severity);
    Core::NovaHealthSnapshot GetHealthSnapshotLocked() const;
    bool FlushLocalSnapshot();
    bool FlushLocalSnapshotLocked();

    mutable std::mutex Mutex_;
    std::mutex LifecycleMutex_;
    std::deque<AstraLog::FLogEntry> Buffer_;
    std::string SinkDirectory_;
    std::string UpdatedAtUtc_;
    std::uint64_t Evicted_ = 0;
    std::uint64_t Rejected_ = 0;
    LocalSink Sink_ = LocalSink::Disabled;
    bool MetadataAttached_ = false;
    bool Running_ = false;
};
