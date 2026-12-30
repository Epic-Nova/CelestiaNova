#ifdef NOVA_RUST_SERVICE
#define NOVA_RUST_MODULE "novaloadbalancerservice"
#define NOVA_RUST_CERTIFICATES
#define NOVA_RUST_TLS_HOST "NOVA_INGRESS_TLS_HOST"
#define NOVA_RUST_TLS_SCOPE "NOVA_INGRESS_TLS_SCOPE"
#include "NovaModule.h"
#else
#include "NovaLoadBalancerService.h"
#include <cstdlib>
#include <stdexcept>
NovaLoadBalancerServiceModule::NovaLoadBalancerServiceModule() = default;
NovaLoadBalancerServiceModule::~NovaLoadBalancerServiceModule() = default;

void NovaLoadBalancerServiceModule::StartupModule() {
    if (!std::getenv("NOVA_INGRESS_CONFIG")) return;
    throw std::runtime_error("NOVA_INGRESS_CONFIG requires a Rust-enabled Celestia build.");

}
void NovaLoadBalancerServiceModule::ShutdownModule() {

}

Core::NovaCapabilityDescriptor NovaLoadBalancerServiceModule::GetCapabilityDescriptor() const {
    Core::NovaCapabilityDescriptor descriptor;
    descriptor.providerId = "novaloadbalancerservice";
    descriptor.displayName = "NovaLoadBalancerService";
    descriptor.description = "TLS ingress and revision-aware routing to Celestia gateway pools.";

    return descriptor;
}

Core::NovaHealthSnapshot NovaLoadBalancerServiceModule::GetHealthSnapshot() const {
    return {"unknown", "Rust ingress was not built.", ""};

}

NOVA_DECLARE_MODULE_FACTORY(NOVA_EXPORT, NovaLoadBalancerServiceModule)
#endif
