#include "NovaFirewallService.h"

#include "LocalIngressRules.h"
#include <cstdlib>
#include <ctime>
#include <iomanip>
#include <sstream>

NovaFirewallServiceModule::NovaFirewallServiceModule() {}
NovaFirewallServiceModule::~NovaFirewallServiceModule() {}

void NovaFirewallServiceModule::StartupModule() {
    const char* enabled = std::getenv("CELESTIA_LOCAL_INTEGRATION");
    Active_.store(enabled && std::string(enabled) == "1");
}

void NovaFirewallServiceModule::ShutdownModule() {
    Active_.store(false);
}

Core::NovaCapabilityDescriptor NovaFirewallServiceModule::GetCapabilityDescriptor() const {
    Core::NovaCapabilityDescriptor descriptor;
    descriptor.providerId = "novafirewallservice";
    descriptor.displayName = "NovaFirewallService";
    descriptor.description = "Request policy for the local loopback gateway.";
    if (Active_.load()) descriptor.serviceCapabilities = {"ingress.policy.evaluate"};
    return descriptor;
}

Core::NovaHealthSnapshot NovaFirewallServiceModule::GetHealthSnapshot() const {
    Core::NovaHealthSnapshot health;
    health.status = Active_.load() ? "healthy" : "unknown";
    health.summary = Active_.load() ? "Loopback request policy is active for the local gateway." : "Local ingress policy is disabled.";
    if (Active_.load()) {
        const auto timestamp = std::time(nullptr); std::tm time{};
#ifdef _WIN32
        gmtime_s(&time, &timestamp);
#else
        gmtime_r(&timestamp, &time);
#endif
        std::ostringstream formatted; formatted << std::put_time(&time, "%Y-%m-%dT%H:%M:%SZ"); health.updatedAtUtc = formatted.str();
    }
    return health;
}

bool NovaFirewallServiceModule::IsLocalIngressPolicyActive() const {
    return Active_.load();
}

Core::LocalIngressDecision NovaFirewallServiceModule::EvaluateLocalIngress(const Core::LocalIngressRequest& request) const {
    if (!Active_.load()) return {false, 503, "ingress_policy_unavailable"};
    return LocalIngressRules::Evaluate(request);
}

NOVA_DECLARE_MODULE_FACTORY(NOVA_EXPORT, NovaFirewallServiceModule)
