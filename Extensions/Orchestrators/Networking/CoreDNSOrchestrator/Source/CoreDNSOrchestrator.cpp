#include "CoreDNSOrchestrator.h"

#include "CoreDNSPlan.h"
#include "DnsSync.h"
#include "SchemaEditor.h"
#include <algorithm>
#include <fstream>
#include "Core/ExtensionRegistry.h"
#include "../../Compose.h"
#include "../../Setup.h"
#include "Core/ProgressTracker.h"

#include <cstdlib>
#include <iostream>
#include <optional>
#include <stdexcept>

namespace {

constexpr auto ExtensionId = "corednsorchestrator";
constexpr auto PlanFlag = "coredns-plan";
#ifdef __linux__
constexpr auto PresetFlag = "coredns-preset";
constexpr auto ViewFlag = "coredns-view";
#endif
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
constexpr auto ImportFlag = "coredns-import";
constexpr auto OriginFlag = "coredns-origin";
constexpr auto SetupFlag = "coredns-setup";
constexpr auto DepthFlag = "configuration-depth";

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
#ifdef __linux__
nlohmann::json PreviewPreset(const std::string& path, const std::string& view) {
    if (view != "internal" && view != "public")
        throw std::invalid_argument("Select the public or internal CoreDNS view.");
    const auto descriptor = Core::ExtensionRegistry::Instance().GetExtensionDescriptorPath(ExtensionId);
    if (descriptor.empty()) throw std::runtime_error("Missing CoreDNS extension descriptor.");
    const auto script = std::filesystem::path(descriptor).parent_path() / "Content/Presets/domain_presets.py";
    struct stat info{};
    if (lstat(script.c_str(), &info) || !S_ISREG(info.st_mode) || (info.st_mode & 0022) ||
        (info.st_uid != 0 && info.st_uid != geteuid()))
        throw std::runtime_error("Missing or unsafe CoreDNS preset generator.");
    const auto input = Core::PrivateDirectory::Read(std::filesystem::u8path(path), 65536);
    Core::LocalProcess::Options options;
    options.timeout = std::chrono::seconds(5);
    options.outputLimit = 1024 * 1024;
    const auto result = Core::LocalProcess::RunWithInput("/usr/bin/python3",
        {"-IB", script.string(), "-", "--view", view}, input, options);
    if (result.exitCode || !result.error.empty())
        throw std::runtime_error("Invalid domain inventory or missing Python 3. Check Content/Presets.");
    // The generator only proposes a plan. Reuse the authoritative parser before exposing it.
    return NovaCoreDNS::ParsePlan(result.output).specification;
}
#endif

nlohmann::json SetupDns(const std::string& profile, const std::string& depth) {
    using Json = nlohmann::json;
    using Setup = Networking::Setup;
    Setup::Label(profile);
    Setup setup(ExtensionId, profile, depth);
    const bool primary = profile == "mirai";
    const auto host = profile + ".epicnova.net";
    const auto bind = setup.Value("CELESTIA_DNS_ADDRESS", "Local DNS IPv4", "127.0.0.1", 1);
    in_addr address{};
    if (inet_pton(AF_INET, bind.c_str(), &address) != 1 || !address.s_addr || (ntohl(address.s_addr) >> 28) >= 14)
        throw std::invalid_argument("Provide a specific DNS listener IPv4.");
    const bool local = bind.rfind("127.", 0) == 0;
    const auto cluster = setup.Value("CELESTIA_DNS_NAMESPACE", "Redis namespace", "staging", 2, true);
    Setup::Label(cluster);
    const auto redis = setup.Value("CELESTIA_DNS_REDIS_HOST", "Private Redis host",
                                   "dns-redis." + cluster + ".epicnova.net", 2, true);
    Setup::Host(redis);
    const auto port = setup.Port("CELESTIA_DNS_REDIS_PORT", "Redis TLS port", 6380, 3, true);
    const auto listener = setup.Port("CELESTIA_DNS_PORT", "DNS port", local ? 10553 : 53, 3);
    const auto rrl = setup.Value("CELESTIA_DNS_RRL", "Response limits (observe/enforce)", "observe", 3);
    const auto published = setup.Value("CELESTIA_DNS_RECORD_IP", "Advertised A record IPv4", bind, 2);
    if (inet_pton(AF_INET, published.c_str(), &address) != 1 || !address.s_addr || (ntohl(address.s_addr) >> 28) >= 14)
        throw std::invalid_argument("Invalid DNS A record.");
    Json spec{{"schema_version", 1}, {"bindAddress", bind}, {"listenPort", listener},
              {"exposure", local ? "loopback" : "authoritative"}, {"rrl", {{"mode", rrl}}},
              {"redisCache", {{"namespace", cluster}, {"host", redis}, {"port", port},
                  {"username", "cache"}, {"usePrivateCA", true}}}, {"zones", Json::array()}};
    spec["telemetry"] = {
        {"metricsPort",setup.Port("CELESTIA_DNS_METRICS_PORT","Local Prometheus port",9153,3)},
        {"healthPort",setup.Port("CELESTIA_DNS_HEALTH_PORT","Local health port",8080,3)},
        {"readyPort",setup.Port("CELESTIA_DNS_READY_PORT","Local readiness port",8181,3)}};
    if (setup.Value("CELESTIA_DNS_DOT", "Private mutual TLS (on/off)", "off", 3) == "on")
        spec["dnsOverTls"] = {{"hostname",host},{"port",setup.Port("CELESTIA_DNS_DOT_PORT","DNS over TLS port",853,3)}};
    else if (setup.context["public"]["CELESTIA_DNS_DOT"] != "off")
        throw std::invalid_argument("Expected on or off for DNS over TLS.");
    Json records = Json::array({{{"name", profile}, {"type", "A"}, {"value", published}}});
    if (primary) {
        spec["zones"].push_back({{"name", "epicnova.net"}, {"primaryNameServer", host},
            {"responsibleMailbox", "hostmaster.epicnova.net"}, {"ttl", 3600}, {"records", records}});
    } else {
        records.push_back({{"name", "@"}, {"type", "NS"}, {"value", host}});
    }
    NovaCoreDNS::ParsePlan(spec.dump());
    auto pgListener = spec;
    pgListener["zones"] = Json::array();
    const auto database = setup.Value("CELESTIA_DNS_POSTGRES_HOST", "PostgreSQL TLS name",
                                      "pg." + cluster + ".epicnova.net", 2, true);
    Setup::Host(database);
    Json membership{{"role", primary ? "primary" : "replica"}, {"namespace", cluster},
                    {"backend", "postgresql"}, {"host", database}, {"address", "10.76.20.1"}, {"port", 5432},
                    {"domains", {"epicnova.net"}}, {"listener", pgListener}};
    auto& out = setup.context["derived"];
    out = {{"hostname", host}, {"primary", "mirai.epicnova.net"}, {"membership", membership},
           {"loopback", local}, {"recordsForPrimary", records}};
    if (primary) {
        out["initialSpecification"] = spec;
        out["databaseSeed"] = {{"service", "dnsdb"}, {"cluster", cluster}};
        out["seed"] = {{"service", "dns"}, {"cluster", cluster}};
    }
    setup.context["secretRefs"] = {{"CELESTIA_DNS_REDIS_PASSWORD", "keyforge://dns/cache"},
        {"databaseReader", "keyforge://postgresql/dns/" + cluster + "/reader"}};
    if (primary) setup.context["secretRefs"]["databaseWriter"] = "keyforge://postgresql/dns/" + cluster + "/writer";
    return setup.context;
}

nlohmann::json Edit(const CanvasCore::LocalAccess& local = {}) {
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
    const auto bound = std::filesystem::exists(root / "cluster.json") &&
        Json::parse(Read(root / "cluster.json")).value("backend", "") == "postgresql";
    const auto draft = editor->EditCollection({
        "CoreDNS   /   revision " + std::to_string(revision), std::string(std::istreambuf_iterator<char>(schema), {}),
        "zones", snapshot.at("specification").dump(), [](const std::string& value) -> std::string {
            try { ParsePlan(value); return {}; }
            catch (const std::exception& e) { return e.what(); }
        }
    });
    if (!draft || (local && !local())) return {{"status", "cancelled"}};
    const auto plan = ParsePlan(*draft);
    if (plan.specification == snapshot.at("specification")) return {{"status", "unchanged"}, {"revision", revision}};
    const Lock lock(root);
    if (local && !local()) return {{"status", "cancelled"}};
    if (bound) {
        if (Show(root, "active").at("revision") != revision)
            throw std::runtime_error("The active revision changed during editing.");
        return Sync(root, "publish", &plan, revision);
    }
    RequireLocalWriter(root);
    return Distribute(root, {{"status", "active"}, {"revision", Apply(root, plan, revision)}});
}

nlohmann::json Service(const std::string& action) {
    using nlohmann::json;
    if (action == "bootstrap" || action == "install") {
        NovaCoreDNS::BootstrapDocker();
        if (action == "bootstrap") return {{"status", "available"}};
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
    if (action == "telemetry") return NovaCoreDNS::Telemetry(spec);
    if (action == "sanitize") return NovaCoreDNS::Sanitize(spec);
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
    if (action == "update") {
        // Only reconcile an already running instance to the pinned release.
        // Compare Docker's actual image ID, not a possibly failed Compose plan.
        if (!std::filesystem::exists(root / "compose.json")) return {{"status", "inactive"}};
        auto args = Networking::ComposeArguments(root, project);
        args.insert(args.end(), {"ps", "-q", "--status", "running", "dns"});
        const auto docker = Networking::Tool("docker");
        const auto current = Core::LocalProcess::Run(docker, args);
        if (current.exitCode || !current.error.empty()) throw std::runtime_error("Cannot inspect the active DNS service.");
        const auto id = current.output.substr(0, current.output.find_first_of("\r\n"));
        if (id.empty()) return {{"status", "inactive"}};
        if (id.size() > 64 || id.find_first_not_of("0123456789abcdef") != std::string::npos)
            throw std::runtime_error("Unexpected Docker identity.");
        const auto running = Core::LocalProcess::Run(docker, {"inspect","--format","{{.Image}}",id});
        if (running.exitCode || running.output.empty()) throw std::runtime_error("Missing DNS image identity.");
        const auto image = Core::LocalProcess::Run(docker, {"image","inspect","--format","{{.Id}}",NovaCoreDNS::PluginImage});
        if (image.exitCode) Service("install");
        else if (image.output == running.output) return {{"status","current"},{"image",NovaCoreDNS::PluginImage}};
    }
    if (action == "up" || action == "update") {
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
    auto receipt = Networking::Compose(root, project, action == "update" ? "up" : action);
    if (action == "status") {
        receipt["revision"] = snapshot.at("revision");
        receipt["role"] = std::filesystem::exists(root / "cluster.json") ?
            json::parse(Core::PrivateDirectory::Read(root / "cluster.json")).at("role") : json("standalone");
        receipt["dnsOverTls"] = spec.contains("dnsOverTls");
        receipt["telemetry"] = spec.contains("telemetry");
        receipt["geoDNS"] = std::any_of(spec.at("zones").begin(), spec.at("zones").end(),
            [](const auto& zone) { return zone.contains("geoDNS"); });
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

#ifndef _WIN32
CanvasCore::LocalEditResult CoreDNSOrchestratorModule::EditLocal(
        const std::string& target, const CanvasCore::LocalAccess& local) {
    using CanvasCore::EditOutcome;
    if (!target.empty() || !local()) return {EditOutcome::Cancelled, {}};
    const auto receipt = Edit(local);
    const auto status = receipt.value("status", "");
    if (status == "cancelled") return {EditOutcome::Cancelled, {}};
    if (status == "unchanged") return {EditOutcome::Unchanged, {}};
    if (status != "active") return {EditOutcome::Failed, "Check the primary and replication status."};
    return {EditOutcome::Completed, "Active DNS revision " + std::to_string(receipt.at("revision").get<std::uint32_t>())};
}
#endif

std::vector<Core::FExtensionCliArgDescriptor> CoreDNSOrchestratorModule::GetCliArgDescriptors() const {
    return {{PlanFlag, "Render a validated authoritative CoreDNS plan from a JSON file.", true},
            {ValidateFlag, "Validate an authoritative CoreDNS JSON specification.", true},
#ifdef __linux__
            {PresetFlag, "Preview a validated DNS specification from a private domain inventory.", true},
            {ViewFlag, "Select public or internal with --coredns-preset.", true},
#endif
            {ImportFlag, "Preview a QuickStart master file with --coredns-origin.", true},
            {OriginFlag, "Supply the expected DNS origin for --coredns-import.", true},
#ifndef _WIN32
            {ExportFlag, "Export a revision as portable RFC 1035 master files and Corefile.", true},
            {SetupFlag, "Prepare a setup context for mirai or a secondary DNS server.", true},
            {DepthFlag, "Setup depth (auto, minimal, normal, advanced).", true},
            {ShowFlag, "Read active or numbered DNS revision.", true},
            {ChangeFlag, "Apply a JSON Patch to the active zones.", true},
            {ServiceFlag, "Manage CoreDNS with bootstrap, install, update, up, down, status, probe, telemetry or sanitize.", true},
            {InventoryFlag, "Preview gateway CNAMEs from a reviewed Celestia registry export.", true},
            {PrivateFlag, "Prepare a separate private resolver and Unbound from a JSON profile.", true},
            {ResolverFlag, "Manage private DNS with up, down or status.", true},
            {EditFlag, "Edit active zones and records in CanvasCore.", false},
            {JoinFlag, "Bind this runtime to a PostgreSQL or Redis profile.", true},
            {SyncFlag, "Initialize, inspect, refresh or retry DNS distribution.", true},
            {PublishFlag, "Publish approved zones through the primary to PostgreSQL.", true},
            {ApplyFlag, "Activate a configuration revision in the managed CoreDNS directory.", true},
            {RollbackFlag, "Activate a saved CoreDNS specification as a new revision.", true},
            {ExpectFlag, "Supply the local revision for apply, change or rollback, or the PostgreSQL revision for publish.", true},
#endif
    };
}

void CoreDNSOrchestratorModule::ApplyCliArgs(const std::vector<Core::FExtensionCliArg>& args) {
    using nlohmann::json;
    try {
        const Core::FExtensionCliArg* command = nullptr;
        std::optional<std::uint32_t> expected;
        std::optional<std::string> origin;
#ifdef __linux__
        std::optional<std::string> view;
#endif
        std::optional<std::string> depth;
        if (args.size() == 1 && args.front().Flag == DepthFlag) return;
        for (const auto& argument : args) {
            if (argument.Flag == DepthFlag && !depth) depth = argument.Value;
            else if (argument.Flag == ExpectFlag && !expected) expected = NovaCoreDNS::ParseRevision(argument.Value);
            else if (argument.Flag == OriginFlag && !origin) origin = argument.Value;
#ifdef __linux__
            else if (argument.Flag == ViewFlag && !view) view = argument.Value;
            else if (!command && argument.Flag == PresetFlag && !argument.Value.empty()) command = &argument;
#endif
            else if (!command && (argument.Flag == SetupFlag || argument.Flag == PlanFlag || argument.Flag == ValidateFlag || argument.Flag == ImportFlag ||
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

        if (origin.has_value() != (command->Flag == ImportFlag))
            throw std::invalid_argument("Use --coredns-import with --coredns-origin.");
#ifdef __linux__
        if (view.has_value() != (command->Flag == PresetFlag))
            throw std::invalid_argument("Use --coredns-preset with --coredns-view public or internal.");
#endif
        if (depth && command->Flag != SetupFlag) throw std::invalid_argument("Configuration depth applies to setup.");
        json result;
#ifndef _WIN32
        const auto& flag = command->Flag;
        const bool edit = flag == ApplyFlag || flag == RollbackFlag || flag == ChangeFlag;
        std::optional<Core::PrivateDirectory::Lock> writer;
        if (edit || flag == JoinFlag || flag == SyncFlag || flag == PublishFlag) {
            writer.emplace(Core::PrivateDirectory::Require(RuntimeRoot()));
            if (edit && flag != ApplyFlag) NovaCoreDNS::RequireLocalWriter(RuntimeRoot());
        }
        if (flag == SetupFlag) result = SetupDns(command->Value, depth.value_or("auto"));
#ifdef __linux__
        else if (flag == PresetFlag) result = PreviewPreset(command->Value, *view);
#endif
        else if (flag == InventoryFlag) result = NovaCoreDNS::InventoryPlan(Core::PrivateDirectory::Require(RuntimeRoot()), command->Value);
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
        if (command->Flag == ImportFlag) {
            result = NovaCoreDNS::ImportQuickStart(std::filesystem::u8path(command->Value), *origin);
        } else if (command->Flag == RollbackFlag) {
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
    descriptor.serviceCapabilities = {"coredns.plan", "coredns.validate", "coredns.import"};
#ifndef _WIN32
#ifdef __linux__
    descriptor.serviceCapabilities.push_back("coredns.preset");
#endif
    descriptor.serviceCapabilities.push_back("coredns.setup");
    descriptor.serviceCapabilities.insert(descriptor.serviceCapabilities.end(), {"coredns.apply", "coredns.rollback", "coredns.show", "coredns.export", "coredns.change", "coredns.service", "coredns.join", "coredns.sync", "coredns.publish", "coredns.edit", "coredns.inventory", "coredns.private", "coredns.resolver"});
#endif
    return descriptor;
}

Core::NovaHealthSnapshot CoreDNSOrchestratorModule::GetHealthSnapshot() const {
    return {"unknown", "Run --coredns-service probe to check TCP and UDP SOA serials.", ""};
}

NOVA_DECLARE_MODULE_FACTORY(NOVA_EXPORT, CoreDNSOrchestratorModule)
