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
    descriptor.serviceCapabilities = { "valve.limit.check", "valve.policy.list" };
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

NOVA_DECLARE_MODULE_FACTORY(NOVA_EXPORT, ValveCoreModule)
