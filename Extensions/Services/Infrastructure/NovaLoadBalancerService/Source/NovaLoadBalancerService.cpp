#include "NovaLoadBalancerService.h"
#include <cstdlib>
#include <stdexcept>
#ifdef NOVA_RUST_SERVICE
#include <cstring>
#include "CertificateProvider.h"
#include "Core/ExtensionRegistry.h"

namespace {
std::int32_t Health(const std::uint8_t* id, std::size_t n) noexcept {
    try {
        if (!id || n > 64) return -1;
        const std::string name(reinterpret_cast<const char*>(id), n);
        if (name != "keyforge" && name != "signalcore") return -1;
        auto* provider = dynamic_cast<Core::INovaCapabilityProvider*>(
            Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance(name));
        return provider && provider->GetHealthSnapshot().status == "healthy";
    } catch (...) { return -1; }
}

// The operator binds a single authorized listener name and scope. No generic
// secret access or private key bytes cross the host function table.
std::size_t Certificate(const std::uint8_t* name, std::size_t n, std::uint32_t publicScope,
                        std::uint8_t* dst, std::size_t capacity) noexcept {
    try {
        auto* allowed = std::getenv("NOVA_INGRESS_TLS_HOST");
        auto* scope = std::getenv("NOVA_INGRESS_TLS_SCOPE");
        if (!allowed || !scope || !name || n > 253 || !dst || publicScope > 1 ||
            std::string(reinterpret_cast<const char*>(name), n) != allowed ||
            std::strcmp(scope, publicScope ? "public" : "internal")) return 0;
        auto* issuer = dynamic_cast<KeyForge::ICertificateProvider*>(
            Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("keyforge"));
        if (!issuer) return 0;
        const auto files = issuer->EnsureCertificate(scope, allowed);
        const auto paths = files.chain + '\0' + files.key;
        if (paths.size() > capacity) return 0;
        std::memcpy(dst, paths.data(), paths.size());
        return paths.size();
    } catch (...) { return 0; }
}
}
#endif

NovaLoadBalancerServiceModule::NovaLoadBalancerServiceModule() = default;
NovaLoadBalancerServiceModule::~NovaLoadBalancerServiceModule() = default;

void NovaLoadBalancerServiceModule::StartupModule() {
    if (!std::getenv("NOVA_INGRESS_CONFIG")) return;
#ifdef NOVA_RUST_SERVICE
    runtime_.Start({1, sizeof(NovaRust::HostV1), Health, Certificate});
#else
    throw std::runtime_error("NOVA_INGRESS_CONFIG requires a Rust-enabled Celestia build.");
#endif
}
void NovaLoadBalancerServiceModule::ShutdownModule() {
#ifdef NOVA_RUST_SERVICE
    runtime_.Stop();
#endif
}

Core::NovaCapabilityDescriptor NovaLoadBalancerServiceModule::GetCapabilityDescriptor() const {
    Core::NovaCapabilityDescriptor descriptor;
    descriptor.providerId = "novaloadbalancerservice";
    descriptor.displayName = "NovaLoadBalancerService";
    descriptor.description = "TLS ingress and revision-aware routing to Celestia gateway pools.";
#ifdef NOVA_RUST_SERVICE
    descriptor.serviceCapabilities = {"gateway.ingress", "gateway.admission", "gateway.drain"};
#endif
    return descriptor;
}

Core::NovaHealthSnapshot NovaLoadBalancerServiceModule::GetHealthSnapshot() const {
#ifdef NOVA_RUST_SERVICE
    return runtime_.Health();
#else
    return {"unknown", "Rust ingress was not built.", ""};
#endif
}

NOVA_DECLARE_MODULE_FACTORY(NOVA_EXPORT, NovaLoadBalancerServiceModule)
