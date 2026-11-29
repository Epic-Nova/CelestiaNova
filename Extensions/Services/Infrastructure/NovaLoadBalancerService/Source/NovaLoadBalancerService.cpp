#include "NovaLoadBalancerService.h"

NovaLoadBalancerServiceModule::NovaLoadBalancerServiceModule() = default;
NovaLoadBalancerServiceModule::~NovaLoadBalancerServiceModule() = default;

void NovaLoadBalancerServiceModule::StartupModule() {}
void NovaLoadBalancerServiceModule::ShutdownModule() {}

Core::NovaCapabilityDescriptor NovaLoadBalancerServiceModule::GetCapabilityDescriptor() const {
    Core::NovaCapabilityDescriptor descriptor;
    descriptor.providerId = "novaloadbalancerservice";
    descriptor.displayName = "NovaLoadBalancerService";
    descriptor.description = "Extension registration for the planned managed load balancer.";
    return descriptor;
}

Core::NovaHealthSnapshot NovaLoadBalancerServiceModule::GetHealthSnapshot() const {
    return {"unknown", "Managed load-balancer runtime is unconfigured.", ""};
}

NOVA_DECLARE_MODULE_FACTORY(NOVA_EXPORT, NovaLoadBalancerServiceModule)
