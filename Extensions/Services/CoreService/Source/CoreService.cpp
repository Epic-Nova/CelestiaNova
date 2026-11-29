#include "CoreService.h"

#if defined(CoreService_EXPORTS)
#define CORESERVICE_CABI_EXPORT NOVA_EXPORT
#else
#define CORESERVICE_CABI_EXPORT
#endif

CoreServiceRequirementResolveResult ResolveRequirementForCoreService(const CoreServiceRequirementResolveRequest& request) {
    return Core::RequirementResolver::ResolveFromDescriptorDefaults(
        request,
        "coreservice",
        "service.environment",
        "environments");
}

extern "C" CORESERVICE_CABI_EXPORT bool CoreService_ResolveRequirement(const void* requestPtr, void* resultPtr) {
    return Core::RequirementResolver::DispatchResolveRequest(requestPtr, resultPtr, ResolveRequirementForCoreService);
}

void CoreServiceModule::StartupModule() {
    // The registry starts declared dependencies before constructing this service.
    running_.store(true);
}

void CoreServiceModule::ShutdownModule() {
    running_.store(false);
}

Core::NovaCapabilityDescriptor CoreServiceModule::GetCapabilityDescriptor() const {
    Core::NovaCapabilityDescriptor descriptor;
    descriptor.providerId = "coreservice";
    descriptor.displayName = "CoreService";
    descriptor.description = "Lifecycle and configuration requirement resolution for Celestia services.";
    descriptor.serviceCapabilities = {"service.runtime.status", "service.env.catalog"};
    return descriptor;
}

Core::NovaHealthSnapshot CoreServiceModule::GetHealthSnapshot() const {
    const bool running = running_.load();
    return {
        running ? "healthy" : "unknown",
        running ? "Core service lifecycle is active." : "Core service lifecycle is inactive.",
        {}
    };
}

NOVA_DECLARE_MODULE_FACTORY(CORESERVICE_CABI_EXPORT, CoreServiceModule)

#undef CORESERVICE_CABI_EXPORT
