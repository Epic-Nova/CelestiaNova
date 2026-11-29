#pragma once

#include "Core/ModuleAPI.h"
#include "Core/IExtensionInterface.h"
#include "ExtensionSpecific/INovaCapabilityProvider.h"
#include "ExtensionSpecific/ILocalIngressPolicy.h"
#include <atomic>

#ifdef NovaFirewallService_EXPORTS
#  define NOVAFIREWALLSERVICE_API NOVA_EXPORT
#else
#  define NOVAFIREWALLSERVICE_API NOVA_IMPORT
#endif

class NOVAFIREWALLSERVICE_API NovaFirewallServiceModule : public IExtensionInterface, public Core::INovaCapabilityProvider, public Core::ILocalIngressPolicy {
public:
    NovaFirewallServiceModule();
    ~NovaFirewallServiceModule() override;

    void StartupModule() override;
    void ShutdownModule() override;

    Core::NovaCapabilityDescriptor GetCapabilityDescriptor() const override;
    Core::NovaHealthSnapshot GetHealthSnapshot() const override;
    bool IsLocalIngressPolicyActive() const override;
    Core::LocalIngressDecision EvaluateLocalIngress(const Core::LocalIngressRequest& request) const override;

private:
    std::atomic<bool> Active_{false};
};
