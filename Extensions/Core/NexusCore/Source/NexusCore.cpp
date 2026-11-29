#include "NexusCore.h"
#include "DaemonStatusSnapshot.h"

#include "Core/NovaLog.h"
#include "Core/StatusApiSurface.h"
#include "Core/ExtensionRegistry.h"

#include <chrono>

NexusCoreModule::NexusCoreModule() = default;
NexusCoreModule::~NexusCoreModule() = default;

void NexusCoreModule::StartupModule() {
    Running_.store(true, std::memory_order_relaxed);
    NOVA_LOG("[NexusCore] Local daemon status aggregation is active.", LogType::Log);
}

void NexusCoreModule::ShutdownModule() {
    Running_.store(false, std::memory_order_relaxed);
    NOVA_LOG("[NexusCore] ShutdownModule called.", LogType::Log);
}

bool NexusCoreModule::ReadCanvasLiveField(const std::string& key, std::string& value) const {
    if (key != "nexus.local.status") {
        return false;
    }

    const auto health = GetHealthSnapshot();
    value = health.status + " | " + health.summary;
    const auto connectivity = GetInstanceConnectivitySnapshot();
    using Role = Core::NovaInstanceConnectivityRole;
    switch (connectivity.Role) {
        case Role::Unknown: value += " Connectivity unknown."; break;
        case Role::Standalone: value += " Standalone."; break;
        case Role::Host: value += " Host."; break;
        case Role::Client: value += " Client."; break;
    }
    value += " Connected instances: " + std::to_string(connectivity.ConnectedInstanceCount) + ".";
    if (!connectivity.Summary.empty()) value += "\n" + connectivity.Summary;
    return true;
}

int NexusCoreModule::GetStatusRoutingPolicyPriority() const {
    return 100;
}

bool NexusCoreModule::AcceptsProviderForDomain(Core::StatusDeclarationDomain domain,
                                               const std::string& providerId) const {
    if (providerId.empty()) {
        return false;
    }

    // NexusCore owns declaration routing policy so domain ownership can live
    // in extensions instead of hardcoded optional-key parsing in Core.
    switch (domain) {
        case Core::StatusDeclarationDomain::HealthEndpoints:
            return providerId == "novaapiservice";
        case Core::StatusDeclarationDomain::ContentEndpoints:
            return providerId == "nexuscore";
        case Core::StatusDeclarationDomain::GrafanaDashboards:
            return providerId == "pulsecore";
        case Core::StatusDeclarationDomain::ServiceCapabilities:
            return providerId == "nexuscore";
        case Core::StatusDeclarationDomain::ContentPacks:
            return providerId == "contentforge";
        case Core::StatusDeclarationDomain::TelemetryStreams:
            return providerId == "pulsecore";
        default:
            return true;
    }
}

Core::NovaCapabilityDescriptor NexusCoreModule::GetCapabilityDescriptor() const {
    Core::NovaCapabilityDescriptor descriptor;
    descriptor.providerId = "nexuscore";
    descriptor.displayName = "NexusCore";
    descriptor.description = "Service-side extension registry and status aggregation core for frontend and API consumption.";
    descriptor.serviceCapabilities = {
        "extensions.list",
        "status.snapshot",
        "status.aggregate.daemon",
        "contentpacks.list",
        "status.routing.policy"
    };
    return descriptor;
}

Core::NovaHealthSnapshot NexusCoreModule::GetHealthSnapshot() const {
    const auto running = Running_.load(std::memory_order_relaxed);
    return {
        running ? "healthy" : "unknown",
        running ? "Local daemon status aggregation is available." : "Local daemon status aggregation is inactive.",
        {},
    };
}

Core::NovaInstanceConnectivitySnapshot NexusCoreModule::GetInstanceConnectivitySnapshot() const {
    auto* mesh = dynamic_cast<Core::IInstanceConnectivityProvider*>(
        Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("meshcore"));
    if (mesh) {
        try {
            return mesh->GetInstanceConnectivitySnapshot();
        } catch (...) {
            return {"meshcore", Core::NovaInstanceConnectivityRole::Unknown, 0, "Mesh connectivity is unavailable."};
        }
    }

    Core::NovaInstanceConnectivitySnapshot snapshot;
    snapshot.ProviderId = "nexuscore";
    snapshot.Role = Core::NovaInstanceConnectivityRole::Standalone;
    snapshot.ConnectedInstanceCount = 0;
    snapshot.Summary = "No MeshCore connectivity provider is currently available.";
    return snapshot;
}

std::string NexusCoreModule::BuildDaemonStatusJson() const {
    NexusCore::DaemonStatusObservation observation;
    auto& registry = Core::ExtensionRegistry::Instance();
    observation.Extensions = registry.BuildExtensionStatusSnapshot();
    observation.Progress = Core::ProgressTracker::Read();
    observation.Connectivity = GetInstanceConnectivitySnapshot();
    observation.HealthEndpoints = Core::StatusApiSurface::ListDeclaredHealthEndpoints();
    observation.ContentEndpoints = Core::StatusApiSurface::ListDeclaredContentEndpoints();
    observation.ServiceCapabilities = Core::StatusApiSurface::ListDeclaredServiceCapabilities();
    observation.ContentPacks = Core::StatusApiSurface::ListDeclaredContentPacks();
    observation.TelemetryStreams = Core::StatusApiSurface::ListDeclaredTelemetryStreams();
    auto* signalBus = dynamic_cast<Core::ISignalNotificationBus*>(registry.GetLoadedExtensionInstance("signalcore"));
    if (signalBus) {
        observation.Signals = NexusCore::ObserveRecentSignals(*signalBus);
    }
    return NexusCore::BuildDaemonStatus(observation, std::chrono::system_clock::now());
}

NOVA_DECLARE_MODULE_FACTORY(NOVA_EXPORT, NexusCoreModule)
