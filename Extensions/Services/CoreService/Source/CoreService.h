#pragma once

#include <atomic>

#include "Core/ModuleAPI.h"
#include "Core/IExtensionInterface.h"
#include "Core/RequirementResolver.h"
#include "ExtensionSpecific/INovaCapabilityProvider.h"

#ifdef CoreService_EXPORTS
#  define CORESERVICE_API NOVA_EXPORT
#else
#  define CORESERVICE_API NOVA_IMPORT
#endif

using CoreServiceRequirementResolveRequest = Core::RequirementResolver::CoreRequirementResolveRequest;
using CoreServiceRequirementResolveResult = Core::RequirementResolver::CoreRequirementResolveResult;

CoreServiceRequirementResolveResult ResolveRequirementForCoreService(const CoreServiceRequirementResolveRequest& request);

class CORESERVICE_API CoreServiceModule : public IExtensionInterface, public Core::INovaCapabilityProvider {
public:
    void StartupModule() override;
    void ShutdownModule() override;

    Core::NovaCapabilityDescriptor GetCapabilityDescriptor() const override;
    Core::NovaHealthSnapshot GetHealthSnapshot() const override;

private:
    std::atomic_bool running_{false};
};
