#pragma once

#include "Core/ModuleAPI.h"
#ifdef NOVA_RUST_SERVICE
#include "NovaRust.h"
#endif
#include "Core/IExtensionInterface.h"
#include "ExtensionSpecific/INovaCapabilityProvider.h"

#ifdef NovaLoadBalancerService_EXPORTS
#  define NOVALOADBALANCERSERVICE_API NOVA_EXPORT
#else
#  define NOVALOADBALANCERSERVICE_API NOVA_IMPORT
#endif

class NOVALOADBALANCERSERVICE_API NovaLoadBalancerServiceModule : public IExtensionInterface, public Core::INovaCapabilityProvider {
#ifdef NOVA_RUST_SERVICE
    NovaRust::Service runtime_;
#endif
public:
    NovaLoadBalancerServiceModule();
    ~NovaLoadBalancerServiceModule() override;

    void StartupModule() override;
    void ShutdownModule() override;

    Core::NovaCapabilityDescriptor GetCapabilityDescriptor() const override;
    Core::NovaHealthSnapshot GetHealthSnapshot() const override;
};
