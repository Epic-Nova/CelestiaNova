#include <algorithm>
#include "ValveCore.h"
#include "PolicyConfig.h"
#include "Core/NovaLog.h"

ValveCoreModule::ValveCoreModule() = default;
ValveCoreModule::~ValveCoreModule() = default;

void ValveCoreModule::StartupModule() {
    if (limiter_.Configure(ValveCore::ReadPolicies(Core::ExtensionDescriptorJson::LoadDescriptorJsonById("valvecore")))) {
        NOVA_LOG("[ValveCore] Local traffic policies are active.", LogType::Log);
    } else {
        NOVA_LOG("[ValveCore] Traffic policy configuration is invalid. Requests requiring ValveCore will be denied.", LogType::Error);
    }
}

void ValveCoreModule::ShutdownModule() {
    limiter_.Stop();
}

Core::NovaCapabilityDescriptor ValveCoreModule::GetCapabilityDescriptor() const {
    Core::NovaCapabilityDescriptor descriptor;
    descriptor.providerId = "valvecore";
    descriptor.displayName = "ValveCore";
    descriptor.description = "Traffic shaping and application-level rate limiting core.";
    descriptor.serviceCapabilities = { "valve.limit.check", "valve.policy.list", "valve.check.v1", "valve.buckets.v1" };
    return descriptor;
}

Core::NovaHealthSnapshot ValveCoreModule::GetHealthSnapshot() const {
    const auto snapshot = limiter_.Snapshot();
    if (snapshot.state == ValveCore::LimiterState::InvalidConfiguration) {
        return {"unhealthy", "Traffic policy configuration is invalid.", {}};
    }
    if (snapshot.state == ValveCore::LimiterState::Stopped) {
        return {"unknown", "Local traffic metering is stopped.", {}};
    }
    return {"healthy", "Local traffic metering. Policies: " + std::to_string(snapshot.policies)
        + ", tracked keys: " + std::to_string(snapshot.keys) + ", admitted: " + std::to_string(snapshot.admitted)
        + ", denied: " + std::to_string(snapshot.denied) + ".", {}};
}

Core::ValveLimitStatus ValveCoreModule::CheckRequestLimit(const std::string& policyName,
                                                          const std::string& limitKey,
                                                          const std::string&) {
    const auto now = std::chrono::time_point_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now());
    return limiter_.Check(policyName, limitKey, now);
}

std::vector<std::string> ValveCoreModule::ListActivePolicies() const {
    return limiter_.ListPolicies();
}

// No native pointers, tokens or headers cross this boundary. A call spends
// exactly one unit. Distinguish an exhausted budget from a policy fault.
bool ValveCoreModule::Invoke(const std::string& caller, const std::string& operation,
                             const std::string& input, std::string& output) {
    if (caller != "novagatewayservice" && caller != "novaloadbalancerservice") return false;
    if (operation == "valve.policies.v1" && input.empty()) {
        output.clear();
        for (const auto& name : ListActivePolicies()) output += name + '\n';
        return true;
    }
    if (operation == "valve.buckets.v1" && input.empty()) {
        // Both admission meters support the same burst and continuous refill.
        // Export the effective configuration, never the tracked client keys.
        auto buckets = nlohmann::json::object();
        for (const auto& rule : limiter_.ActiveRules()) {
            buckets[rule.name] = {rule.capacity, rule.requestsPerInterval, rule.intervalMillis};
        }
        output = buckets.dump();
        return !buckets.empty();
    }
    const auto split = input.find('\n');
    if (operation != "valve.check.v1" || input.size() > 256 || split == std::string::npos
        || input.find('\n', split + 1) != std::string::npos) return false;
    const auto result = CheckRequestLimit(input.substr(0, split), input.substr(split + 1), {});
    if (result.Allowed) output = "0";
    else if (result.Reason == "rate-limited" || result.Reason == "key-capacity-exhausted")
        output = std::to_string(std::max<int64_t>(1, result.ResetTimeSeconds));
    else return false;
    return true;
}

NOVA_DECLARE_MODULE_FACTORY(NOVA_EXPORT, ValveCoreModule)
