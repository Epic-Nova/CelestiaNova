#pragma once

#include "Core/ModuleAPI.h"
#include "Core/IExtensionInterface.h"
#include "ExtensionSpecific/INovaCapabilityProvider.h"
#include "TelemetryStore.h"

#include <condition_variable>
#include <mutex>
#include <thread>

namespace Core {
class ISignalNotificationBus;
}

#ifdef PulseCore_EXPORTS
#  define PULSECORE_API NOVA_EXPORT
#else
#  define PULSECORE_API NOVA_IMPORT
#endif

class PULSECORE_API PulseCoreModule : public IExtensionInterface,
                                    public Core::INovaCapabilityProvider,
                                    public PulseCore::IPulseTelemetryProvider {
public:
    PulseCoreModule();
    ~PulseCoreModule() override;

    void StartupModule() override;
    void ShutdownModule() override;

    Core::NovaCapabilityDescriptor GetCapabilityDescriptor() const override;
    Core::NovaHealthSnapshot GetHealthSnapshot() const override;

    PulseCore::IngestResult IngestTelemetry(const PulseCore::TelemetrySample& sample) override;
    std::vector<PulseCore::TelemetryStream> ListTelemetryStreams() const override;
    std::vector<PulseCore::TelemetrySample> QueryTelemetry(
        const std::string& sourceId, const std::string& metricId,
        PulseCore::TelemetryTime since, std::size_t limit) const override;

private:
    void CollectTelemetry(Core::ISignalNotificationBus* signals);

    PulseCore::TelemetryStore store_;
    mutable std::mutex mutex_;
    std::condition_variable wake_;
    std::thread worker_;
    bool running_ = false;
    bool accepting_ = false;
    bool collectorFailed_ = false;
    bool warming_ = true;
    bool hostComplete_ = false;
    bool persistenceReady_ = false;
    PulseCore::TelemetryTime lastObservation_;
    std::chrono::steady_clock::time_point lastCollection_;
};
