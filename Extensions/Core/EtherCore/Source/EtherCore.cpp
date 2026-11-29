#include "EtherCore.h"
#include "Core/ExtensionRegistry.h"

Core::NovaCapabilityDescriptor EtherCoreModule::GetCapabilityDescriptor() const {
    Core::NovaCapabilityDescriptor descriptor;
    descriptor.providerId = "ethercore";
    descriptor.displayName = "EtherCore";
    descriptor.description = "Reports locally measured secure overlay status.";
    descriptor.serviceCapabilities = {"ether.tunnel.status"};
    return descriptor;
}

Core::NovaHealthSnapshot EtherCoreModule::GetHealthSnapshot() const {
    if (!running_.load()) {
        return {"unknown", "EtherCore is inactive.", {}};
    }
    auto* wireguard = dynamic_cast<Core::INovaCapabilityProvider*>(
        Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("wireguardorchestrator"));
    if (!wireguard) {
        return {"unhealthy", "The overlay status provider is unavailable.", {}};
    }
    return wireguard->GetHealthSnapshot();
}

void EtherCoreModule::StartupModule() {
    running_.store(true);
}

void EtherCoreModule::ShutdownModule() {
    running_.store(false);
}

NOVA_DECLARE_MODULE_FACTORY(NOVA_EXPORT, EtherCoreModule)
