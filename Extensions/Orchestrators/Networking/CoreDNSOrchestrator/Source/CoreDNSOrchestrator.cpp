#include "CoreDNSOrchestrator.h"

#include "CoreDNSPlan.h"
#include "DnsSync.h"
#include "SchemaEditor.h"
#include <fstream>
#include "Core/ExtensionRegistry.h"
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
constexpr auto JoinFlag = "coredns-join";
constexpr auto ResolverFlag = "coredns-resolver";
constexpr auto PrivateFlag = "coredns-private";
constexpr auto InventoryFlag = "coredns-inventory";
constexpr auto EditFlag = "coredns-edit";
constexpr auto SyncFlag = "coredns-sync";
constexpr auto PublishFlag = "coredns-publish";
constexpr auto ExpectFlag = "coredns-expect";

std::filesystem::path RuntimeRoot() {
    const auto* value = std::getenv("CELESTIA_COREDNS_RUNTIME_ROOT");
    if (!value || !*value) throw std::runtime_error("The managed CoreDNS runtime directory is unconfigured.");
    const auto path = std::filesystem::u8path(value);
#ifndef _WIN32
    const auto* resolver = std::getenv("CELESTIA_DNS_PRIVATE_ROOT");
    if ((resolver && *resolver && path == std::filesystem::u8path(resolver).lexically_normal()) ||
        std::filesystem::exists(path / "private.conf") || std::filesystem::exists(path / "port"))
        throw std::runtime_error("Use separate authoritative and private DNS runtime directories.");
#endif
    return path;
}

#ifndef _WIN32
nlohmann::json Edit() {
    using namespace NovaCoreDNS;
    using namespace Core::PrivateDirectory;
    const auto root = Require(RuntimeRoot());
    if (!isatty(STDIN_FILENO) || !isatty(STDOUT_FILENO))
        throw std::runtime_error("The Canvas editor requires a terminal.");
    if (std::filesystem::exists(root / "cluster.json") && Json::parse(Read(root / "cluster.json")).at("role") == "replica")
        throw std::runtime_error("Manage zones on the primary.");
    auto* editor = dynamic_cast<CanvasCore::ISchemaEditor*>(
        Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("canvascore"));
    if (!editor) throw std::runtime_error("Missing CanvasCore schema editor.");
    const auto descriptor = Core::ExtensionRegistry::Instance().GetExtensionDescriptorPath(ExtensionId);
    std::ifstream schema(Path(descriptor).parent_path() / "Content/Schemas/coredns-zone-management.schema.json");
    if (!schema) throw std::runtime_error("Missing DNS schema.");
    const auto snapshot = Show(root, "active");
    const auto revision = snapshot.at("revision").get<std::uint32_t>();
    const auto bound = std::filesystem::exists(root / "attachment.json");
    const auto checkpoint = bound ? Read(root / "attachment.json") : "";
    const auto draft = editor->EditCollection({
        "CoreDNS   /   revision " + std::to_string(revision), std::string(std::istreambuf_iterator<char>(schema), {}),
        "zones", snapshot.at("specification").dump(), [](const std::string& value) -> std::string {
            try { ParsePlan(value); return {}; }
            catch (const std::exception& e) { return e.what(); }
        }
    });
    if (!draft) return {{"status", "cancelled"}};
    const auto plan = ParsePlan(*draft);
    if (plan.specification == snapshot.at("specification")) return {{"status", "unchanged"}, {"revision", revision}};
    const Lock lock(root);
    if (bound) {
        if (Read(root / "attachment.json") != checkpoint || Show(root, "active").at("revision") != revision)
            throw std::runtime_error("The active revision changed during editing.");
        return Sync(root, "publish", &plan, Json::parse(checkpoint).at("generation").get<std::uint32_t>());
    }
    RequireLocalWriter(root);
    return Distribute(root, {{"status", "active"}, {"revision", Apply(root, plan, revision)}});
}

nlohmann::json Service(const std::string& action) {
    using nlohmann::json;
    if (action == "install") {
        const auto descriptor = Core::ExtensionRegistry::Instance().GetExtensionDescriptorPath(ExtensionId);
        if (descriptor.empty()) throw std::runtime_error("Missing CoreDNS plugin assets.");
        const auto source = std::filesystem::path(descriptor).parent_path() / "Content/Plugins";
        Core::LocalProcess::Options options;
        options.timeout = std::chrono::minutes(20);
        options.outputLimit = 4194304;
        const auto build = Core::LocalProcess::Run(Networking::Tool("docker"),
            {"build", "--tag", NovaCoreDNS::PluginImage, source.string()}, options);
        if (build.exitCode || !build.error.empty()) throw std::runtime_error("CoreDNS plugin build failed. Check Docker BuildKit and Go downloads.");
        return {{"status", "installed"}, {"image", NovaCoreDNS::PluginImage}};
    }
    const auto root = Core::PrivateDirectory::Require(RuntimeRoot());
    const Core::PrivateDirectory::Lock lock(root);
    const auto snapshot = NovaCoreDNS::Show(root, "active");
    const auto& spec = snapshot.at("specification");
    const auto port = std::to_string(spec.at("listenPort").get<int>());
    auto bind = spec.at("bindAddress").get<std::string>();
    if (action == "probe") {
        if (bind == "0.0.0.0") bind = "127.0.0.1";
        if (bind == "::") bind = "::1";
        if (spec.at("zones").empty()) {
            for (const auto* transport : {"+tcp", "+notcp"}) {
                const auto query = Core::LocalProcess::Run(Networking::Tool("dig"), {"-r", "@" + bind, "-p", port, "+noall", "+comments",
                    "+norecurse", "+tries=1", "+time=1", transport, "-q", ".", "-t", "SOA"});
                if (query.exitCode || query.output.find("status: REFUSED,") == std::string::npos)
                    throw std::runtime_error("Expected CoreDNS to refuse queries on both UDP and TCP.");
            }
            return {{"status", "empty"}, {"revision", snapshot.at("revision")}};
        }
        for (const auto& zone : spec.at("zones")) {
            for (const auto* transport : {"+tcp", "+notcp"}) {
                const auto query = Core::LocalProcess::Run(Networking::Tool("dig"), {"-r", "@" + bind, "-p", port, "+short", "+norecurse",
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
    auto project = "celestia-dns-" + bind + "-" + port;
    for (char& ch : project) {
        if (ch == ':' || ch == '.') ch = '-';
        if (ch >= 'A' && ch <= 'F') ch = static_cast<char>(ch + ('a' - 'A'));
    }
    if (action == "up") {
        const auto info = Core::LocalProcess::Run(Networking::Tool("docker"), {"info", "--format", "{{json .SecurityOptions}}"});
        if (info.exitCode) throw std::runtime_error("Local Docker required.");
        const bool rootless = info.output.find("rootless") != std::string::npos;
        const json service{
            {"image", "coredns/coredns:1.15.0"}, {"network_mode", "host"}, {"restart", "unless-stopped"},
            {"read_only", true}, {"cap_drop", {"ALL"}}, {"cap_add", rootless ? json::array({"NET_BIND_SERVICE", "DAC_READ_SEARCH"}) : json::array({"NET_BIND_SERVICE"})},
            {"user", rootless ? "0:0" : std::to_string(geteuid()) + ":" + std::to_string(getegid())},
            {"command", {"-conf", (root / "Corefile").string()}},
            {"volumes", {root.string() + ":" + root.string() + ":ro"}}
        };
        json services{{"dns", service}};
        NovaCoreDNS::ConfigureCache(root, spec, project, services);
        Core::PrivateDirectory::Write(root / "compose.json", json{{"services", services}}.dump(2));
    }
    auto receipt = Networking::Compose(root, project, action);
    if (action == "status") {
        receipt["revision"] = snapshot.at("revision");
        receipt["role"] = std::filesystem::exists(root / "cluster.json") ?
            json::parse(Core::PrivateDirectory::Read(root / "cluster.json")).at("role") : json("standalone");
        receipt["redisCache"] = spec.contains("redisCache");
        const auto exposure = spec.value("exposure", "loopback");
        const bool local = bind == "127.0.0.1" || bind == "::1";
        receipt["endpoints"] = {{"internal", json::array()}, {"public", json::array()}};
        for (const auto* protocol : {"udp", "tcp"})
            receipt["endpoints"][local ? "internal" : "public"].push_back({{"address", bind},
                {"protocol", protocol}, {"ports", {spec.at("listenPort")}}, {"exposure", exposure}});
    }
    return receipt;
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
            {ServiceFlag, "Manage CoreDNS with install, up, down, status or probe.", true},
            {InventoryFlag, "Preview gateway CNAMEs from a reviewed Auth inventory export.", true},
            {PrivateFlag, "Prepare a separate private resolver and Unbound from a JSON profile.", true},
            {ResolverFlag, "Manage private DNS with up, down or status.", true},
            {EditFlag, "Edit active zones and records in CanvasCore.", false},
            {JoinFlag, "Bind this runtime to a primary or replica Redis profile.", true},
            {SyncFlag, "Initialize, inspect, refresh or retry DNS distribution.", true},
            {PublishFlag, "Publish approved zones through the primary to the Auth API.", true},
            {ApplyFlag, "Activate a configuration revision in the managed CoreDNS directory.", true},
            {RollbackFlag, "Activate a saved CoreDNS specification as a new revision.", true},
            {ExpectFlag, "Supply the local revision for apply, change or rollback, or the Auth generation for publish.", true},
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
                     argument.Flag == JoinFlag || argument.Flag == SyncFlag || argument.Flag == PublishFlag ||
                     argument.Flag == InventoryFlag || argument.Flag == ResolverFlag || argument.Flag == PrivateFlag ||
                     argument.Flag == ChangeFlag || argument.Flag == ServiceFlag || argument.Flag == EditFlag) &&
                     (!argument.Value.empty() || argument.Flag == EditFlag)) command = &argument;
            else throw std::invalid_argument("Supply one CoreDNS command and the expected revision for changes.");
        }
        if (!command || expected.has_value() != (command->Flag == ApplyFlag || command->Flag == RollbackFlag || command->Flag == ChangeFlag || command->Flag == PublishFlag)) {
            throw std::invalid_argument("Supply one CoreDNS command and the expected revision for changes.");
        }

        json result;
#ifndef _WIN32
        const auto& flag = command->Flag;
        const bool edit = flag == ApplyFlag || flag == RollbackFlag || flag == ChangeFlag;
        std::optional<Core::PrivateDirectory::Lock> writer;
        if (edit || flag == JoinFlag || flag == SyncFlag || flag == PublishFlag) {
            writer.emplace(Core::PrivateDirectory::Require(RuntimeRoot()));
            if (edit && flag != ApplyFlag) NovaCoreDNS::RequireLocalWriter(RuntimeRoot());
        }
        if (flag == InventoryFlag) result = NovaCoreDNS::InventoryPlan(Core::PrivateDirectory::Require(RuntimeRoot()), command->Value);
        else if (flag == PrivateFlag) result = NovaCoreDNS::Resolver("prepare", command->Value);
        else if (flag == ResolverFlag) {
            if (command->Value == "prepare") throw std::invalid_argument("Use --coredns-private with a profile.");
            result = NovaCoreDNS::Resolver(command->Value);
        }
        else if (flag == EditFlag) result = Edit();
        else if (flag == SyncFlag) result = NovaCoreDNS::Sync(RuntimeRoot(), command->Value);
        else if (flag == JoinFlag) result = NovaCoreDNS::Join(RuntimeRoot(), command->Value);
        else if (flag == PublishFlag) {
            const auto plan = NovaCoreDNS::ReadPlan(command->Value);
            result = NovaCoreDNS::Sync(RuntimeRoot(), "publish", &plan, expected);
        } else if (command->Flag == ShowFlag || command->Flag == ExportFlag)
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
#ifndef _WIN32
            if (command->Flag == ApplyFlag) NovaCoreDNS::RequireLocalWriter(RuntimeRoot(), &plan);
#endif
            if (command->Flag == ApplyFlag) result = {{"status", "active"}, {"revision", NovaCoreDNS::Apply(RuntimeRoot(), plan, *expected)}};
            else if (command->Flag == ValidateFlag) result = {{"status", "valid"}, {"zones", plan.zones.size()}};
            else result = NovaCoreDNS::RenderPlan(plan);
        }
#ifndef _WIN32
        if (edit) result = NovaCoreDNS::Distribute(RuntimeRoot(), std::move(result));
#endif
        std::cout << (result.dump() + "\n") << std::flush;
        Core::ProgressTracker::Publish({"coredns-action", ExtensionId, "CoreDNS operation completed.", 100, false, false});
    } catch (const std::exception& error) {
        std::cout << (json{{"status", "failed"}, {"error", error.what()}}.dump() + "\n") << std::flush;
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
    descriptor.serviceCapabilities.insert(descriptor.serviceCapabilities.end(), {"coredns.apply", "coredns.rollback", "coredns.show", "coredns.export", "coredns.change", "coredns.service", "coredns.join", "coredns.sync", "coredns.publish", "coredns.edit", "coredns.inventory", "coredns.private", "coredns.resolver"});
#endif
    return descriptor;
}

Core::NovaHealthSnapshot CoreDNSOrchestratorModule::GetHealthSnapshot() const {
    return {"unknown", "Run --coredns-service probe to check TCP and UDP SOA serials.", ""};
}

NOVA_DECLARE_MODULE_FACTORY(NOVA_EXPORT, CoreDNSOrchestratorModule)
