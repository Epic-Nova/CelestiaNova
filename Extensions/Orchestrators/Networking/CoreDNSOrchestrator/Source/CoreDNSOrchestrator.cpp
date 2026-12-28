#include "CoreDNSOrchestrator.h"

#include "CoreDNSPlan.h"
#include "../../Compose.h"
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
constexpr auto ShowFlag = "coredns-show";
constexpr auto ExportFlag = "coredns-export";
constexpr auto ChangeFlag = "coredns-change";
constexpr auto ServiceFlag = "coredns-service";
constexpr auto ExpectFlag = "coredns-expect";

std::filesystem::path RuntimeRoot() {
    const auto* value = std::getenv("CELESTIA_COREDNS_RUNTIME_ROOT");
    if (!value || !*value) throw std::runtime_error("The managed CoreDNS runtime directory is unconfigured.");
    return std::filesystem::u8path(value);
}

#ifndef _WIN32
nlohmann::json Service(const std::string& action) {
    using nlohmann::json;
    const auto root = RuntimeRoot();
    const auto snapshot = NovaCoreDNS::Show(root, "active");
    const auto& spec = snapshot.at("specification");
    const auto port = std::to_string(spec.at("listenPort").get<int>());
    auto bind = spec.at("bindAddress").get<std::string>();
    if (action == "probe") {
        if (bind == "0.0.0.0") bind = "127.0.0.1";
        if (bind == "::") bind = "::1";
        if (spec.at("zones").empty()) {
            for (const auto* transport : {"+tcp", "+notcp"}) {
                const auto query = Core::LocalProcess::Run("dig", {"-r", "@" + bind, "-p", port, "+noall", "+comments",
                    "+norecurse", "+tries=1", "+time=1", transport, "-q", ".", "-t", "SOA"});
                if (query.exitCode || query.output.find("status: REFUSED,") == std::string::npos)
                    throw std::runtime_error("Expected CoreDNS to refuse queries on both UDP and TCP.");
            }
            return {{"status", "empty"}, {"revision", snapshot.at("revision")}};
        }
        for (const auto& zone : spec.at("zones")) {
            for (const auto* transport : {"+tcp", "+notcp"}) {
                const auto query = Core::LocalProcess::Run("dig", {"-r", "@" + bind, "-p", port, "+short", "+norecurse",
                    "+tries=1", "+time=1", transport, "-q", zone.at("name").get<std::string>(), "-t", "SOA"});
                std::istringstream input(query.output);
                std::string server, mailbox;
                std::uint32_t serial;
                if (query.exitCode || !(input >> server >> mailbox >> serial) || serial != snapshot.at("revision"))
                    throw std::runtime_error("SOA revision not observed on both UDP and TCP. Check dig and CoreDNS reload.");
            }
        }
        return {{"status", "healthy"}, {"revision", snapshot.at("revision")}, {"zones", spec.at("zones").size()}};
    }
    const Core::PrivateDirectory::Lock lock(root);
    if (action == "up") {
        const auto info = Core::LocalProcess::Run("docker", {"info", "--format", "{{json .SecurityOptions}}"});
        if (info.exitCode) throw std::runtime_error("Local Docker required.");
        const bool rootless = info.output.find("rootless") != std::string::npos;
        const json service{
            {"image", "coredns/coredns:1.15.0"}, {"network_mode", "host"}, {"restart", "unless-stopped"},
            {"read_only", true}, {"cap_drop", {"ALL"}}, {"cap_add", rootless ? json::array({"NET_BIND_SERVICE", "DAC_READ_SEARCH"}) : json::array({"NET_BIND_SERVICE"})},
            {"user", rootless ? "0:0" : std::to_string(geteuid()) + ":" + std::to_string(getegid())},
            {"command", {"-conf", (root / "Corefile").string()}},
            {"volumes", {root.string() + ":" + root.string() + ":ro"}}
        };
        Core::PrivateDirectory::Write(root / "compose.json", json{{"services", {{"dns", service}}}}.dump(2));
    }
    for (char& ch : bind) {
        if (ch == ':' || ch == '.') ch = '-';
        if (ch >= 'A' && ch <= 'F') ch = static_cast<char>(ch + ('a' - 'A'));
    }
    return Networking::Compose(root, "celestia-dns-" + bind + "-" + port, action);
}
#endif
} // namespace

CoreDNSOrchestratorModule::CoreDNSOrchestratorModule() = default;
CoreDNSOrchestratorModule::~CoreDNSOrchestratorModule() = default;

void CoreDNSOrchestratorModule::StartupModule() {}
void CoreDNSOrchestratorModule::ShutdownModule() {}

std::vector<Core::FExtensionCliArgDescriptor> CoreDNSOrchestratorModule::GetCliArgDescriptors() const {
    return {{PlanFlag, "Render a validated authoritative CoreDNS plan from a JSON file.", true},
            {ValidateFlag, "Validate an authoritative CoreDNS JSON specification.", true},
#ifndef _WIN32
            {ExportFlag, "Export a revision as portable RFC 1035 master files and Corefile.", true},
            {ShowFlag, "Read active or numbered DNS revision.", true},
            {ChangeFlag, "Apply a JSON Patch to the active zones.", true},
            {ServiceFlag, "Manage CoreDNS with up, down, status or probe.", true},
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
                     argument.Flag == ApplyFlag || argument.Flag == RollbackFlag || argument.Flag == ShowFlag || argument.Flag == ExportFlag ||
                     argument.Flag == ChangeFlag || argument.Flag == ServiceFlag) && !argument.Value.empty()) command = &argument;
            else throw std::invalid_argument("Supply one CoreDNS command and the expected revision for changes.");
        }
        if (!command || expected.has_value() != (command->Flag == ApplyFlag || command->Flag == RollbackFlag || command->Flag == ChangeFlag)) {
            throw std::invalid_argument("Supply one CoreDNS command and the expected revision for changes.");
        }

        json result;
#ifndef _WIN32
        if (command->Flag == ShowFlag || command->Flag == ExportFlag)
            result = NovaCoreDNS::Show(RuntimeRoot(), command->Value, command->Flag == ExportFlag);
        else if (command->Flag == ServiceFlag) result = Service(command->Value);
        else if (command->Flag == ChangeFlag) {
            result = {{"status", "active"}, {"revision", NovaCoreDNS::Change(RuntimeRoot(), command->Value, *expected)}};
        } else
#endif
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
    descriptor.serviceCapabilities.insert(descriptor.serviceCapabilities.end(), {"coredns.apply", "coredns.rollback", "coredns.show", "coredns.export", "coredns.change", "coredns.service"});
#endif
    return descriptor;
}

Core::NovaHealthSnapshot CoreDNSOrchestratorModule::GetHealthSnapshot() const {
    return {"unknown", "Run --coredns-service probe to check TCP and UDP SOA serials.", ""};
}

NOVA_DECLARE_MODULE_FACTORY(NOVA_EXPORT, CoreDNSOrchestratorModule)
