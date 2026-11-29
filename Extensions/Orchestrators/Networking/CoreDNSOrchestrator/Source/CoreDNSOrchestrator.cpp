#include "CoreDNSOrchestrator.h"

#include "CoreDNSPlan.h"
#include "Core/ProgressTracker.h"

#include <cstdlib>
#include <iostream>
#include <optional>
#include <stdexcept>

namespace {

constexpr auto ExtensionId = "corednsorchestrator";
constexpr auto PlanFlag = "coredns-plan";
constexpr auto ValidateFlag = "coredns-validate";
constexpr auto ApplyFlag = "coredns-apply";
constexpr auto RollbackFlag = "coredns-rollback";
constexpr auto ExpectFlag = "coredns-expect";

std::filesystem::path RuntimeRoot() {
    const auto* value = std::getenv("CELESTIA_COREDNS_RUNTIME_ROOT");
    if (!value || !*value) throw std::runtime_error("The managed CoreDNS runtime directory is unconfigured.");
    return std::filesystem::u8path(value);
}

} // namespace

CoreDNSOrchestratorModule::CoreDNSOrchestratorModule() = default;
CoreDNSOrchestratorModule::~CoreDNSOrchestratorModule() = default;

void CoreDNSOrchestratorModule::StartupModule() {}
void CoreDNSOrchestratorModule::ShutdownModule() {}

std::vector<Core::FExtensionCliArgDescriptor> CoreDNSOrchestratorModule::GetCliArgDescriptors() const {
    return {{PlanFlag, "Render a validated authoritative CoreDNS plan from a JSON file.", true},
            {ValidateFlag, "Validate an authoritative CoreDNS JSON specification.", true},
#ifndef _WIN32
            {ApplyFlag, "Activate a configuration revision in the managed CoreDNS directory.", true},
            {RollbackFlag, "Activate a saved CoreDNS specification as a new revision.", true},
            {ExpectFlag, "Supply the expected current revision for CoreDNS apply or rollback.", true},
#endif
    };
}

void CoreDNSOrchestratorModule::ApplyCliArgs(const std::vector<Core::FExtensionCliArg>& args) {
    using nlohmann::json;
    try {
        const Core::FExtensionCliArg* command = nullptr;
        std::optional<std::uint32_t> expected;
        for (const auto& argument : args) {
            if (argument.Flag == ExpectFlag && !expected) expected = NovaCoreDNS::ParseRevision(argument.Value);
            else if (!command && (argument.Flag == PlanFlag || argument.Flag == ValidateFlag ||
                     argument.Flag == ApplyFlag || argument.Flag == RollbackFlag) && !argument.Value.empty()) command = &argument;
            else throw std::invalid_argument("Supply one CoreDNS command and the expected revision for changes.");
        }
        if (!command || expected.has_value() != (command->Flag == ApplyFlag || command->Flag == RollbackFlag)) {
            throw std::invalid_argument("Supply one CoreDNS command and the expected revision for changes.");
        }

        json result;
        if (command->Flag == RollbackFlag) {
            const auto source = NovaCoreDNS::ParseRevision(command->Value);
            result = {{"status", "active"}, {"revision", NovaCoreDNS::Rollback(RuntimeRoot(), source, *expected)}, {"restored_from", source}};
        } else {
            const auto plan = NovaCoreDNS::ReadPlan(std::filesystem::u8path(command->Value));
            if (command->Flag == ApplyFlag) result = {{"status", "active"}, {"revision", NovaCoreDNS::Apply(RuntimeRoot(), plan, *expected)}};
            else if (command->Flag == ValidateFlag) result = {{"status", "valid"}, {"zones", plan.zones.size()}};
            else result = NovaCoreDNS::RenderPlan(plan);
        }
        std::cout << result.dump() << '\n';
        Core::ProgressTracker::Publish({"coredns-action", ExtensionId, "CoreDNS operation completed.", 100, false, false});
    } catch (const std::exception& error) {
        std::cout << json{{"status", "failed"}, {"error", error.what()}}.dump() << '\n';
        Core::ProgressTracker::Publish({"coredns-action", ExtensionId, "CoreDNS operation failed.", 100, false, true});
    }
}

Core::NovaCapabilityDescriptor CoreDNSOrchestratorModule::GetCapabilityDescriptor() const {
    Core::NovaCapabilityDescriptor descriptor;
    descriptor.providerId = ExtensionId;
    descriptor.displayName = "CoreDNSOrchestrator";
    descriptor.description = "Validates and manages versioned authoritative CoreDNS configurations.";
    descriptor.serviceCapabilities = {"coredns.plan", "coredns.validate"};
#ifndef _WIN32
    descriptor.serviceCapabilities.insert(descriptor.serviceCapabilities.end(), {"coredns.apply", "coredns.rollback"});
#endif
    return descriptor;
}

Core::NovaHealthSnapshot CoreDNSOrchestratorModule::GetHealthSnapshot() const {
    return {"unknown", "CoreDNS process health requires an external DNS observation.", ""};
}

NOVA_DECLARE_MODULE_FACTORY(NOVA_EXPORT, CoreDNSOrchestratorModule)
