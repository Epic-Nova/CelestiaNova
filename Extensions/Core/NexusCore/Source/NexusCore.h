#pragma once

#include "Core/ModuleAPI.h"
#include "Core/IExtensionInterface.h"
#include "ExtensionSpecific/ICanvasLiveFieldProvider.h"
#include "ExtensionSpecific/INovaCapabilityProvider.h"
#include "ExtensionSpecific/IStatusRoutingPolicyProvider.h"
#include "ExtensionSpecific/IInstanceConnectivityProvider.h"
#include "ExtensionSpecific/IStatusSnapshotProvider.h"

#include <atomic>

#ifdef NexusCore_EXPORTS
#  define NEXUSCORE_API NOVA_EXPORT
#else
#  define NEXUSCORE_API NOVA_IMPORT
#endif

class NEXUSCORE_API NexusCoreModule : public IExtensionInterface,
                                      public Core::ICanvasLiveFieldProvider,
                                      public Core::INovaCapabilityProvider,
                                      public Core::IStatusRoutingPolicyProvider,
                                      public Core::IInstanceConnectivityProvider,
                                      public Core::IStatusSnapshotProvider {
public:
    NexusCoreModule();
    ~NexusCoreModule() override;

    void StartupModule() override;
    void ShutdownModule() override;
    bool ReadCanvasLiveField(const std::string& key, std::string& value) const override;

    Core::NovaCapabilityDescriptor GetCapabilityDescriptor() const override;
    Core::NovaHealthSnapshot GetHealthSnapshot() const override;

    int GetStatusRoutingPolicyPriority() const override;
    bool AcceptsProviderForDomain(Core::StatusDeclarationDomain domain,
                                  const std::string& providerId) const override;

    Core::NovaInstanceConnectivitySnapshot GetInstanceConnectivitySnapshot() const override;
    std::string BuildDaemonStatusJson() const override;

private:
    std::atomic<bool> Running_{false};
};
