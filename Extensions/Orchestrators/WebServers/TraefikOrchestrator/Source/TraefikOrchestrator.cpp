#include "TraefikOrchestrator.h"

TraefikOrchestratorModule::TraefikOrchestratorModule() = default;
TraefikOrchestratorModule::~TraefikOrchestratorModule() = default;

void TraefikOrchestratorModule::StartupModule() {}
void TraefikOrchestratorModule::ShutdownModule() {}

Core::NovaCapabilityDescriptor TraefikOrchestratorModule::GetCapabilityDescriptor() const {
    Core::NovaCapabilityDescriptor descriptor;
    descriptor.providerId = "traefikorchestrator";
    descriptor.displayName = "TraefikOrchestrator";
    descriptor.description = "Extension registration for the planned Traefik lifecycle.";
    return descriptor;
}

Core::NovaHealthSnapshot TraefikOrchestratorModule::GetHealthSnapshot() const {
    return {"unknown", "Traefik health is provided by the active deployment's probe.", ""};
}

NOVA_DECLARE_MODULE_FACTORY(NOVA_EXPORT, TraefikOrchestratorModule)
