#include "DnsSync.h"

#ifndef _WIN32
#include "../../Compose.h"
#include "Core/ExtensionRegistry.h"
#include "KeyForgeDeploymentContracts.h"
#include "CertificateProvider.h"

#include <algorithm>
#include <fstream>

namespace NovaCoreDNS {


namespace {
namespace Private = Core::PrivateDirectory;
namespace fs = std::filesystem;

// Credentials and the transient synchronization directory must never be
// descendants of the zone directory mounted into the answering process.
Path Secrets(const Path& root, const std::string& id) {
    const auto runtime = Private::Root("CELESTIA_RUNTIME_ROOT");
    const auto directory = runtime / "dns-credentials";
    if (directory == root || directory.string().rfind(root.string() + "/", 0) == 0)
        throw std::invalid_argument("Separate DNS credential storage from served data.");
    return Private::Require(Private::Require(directory, true) / id, true);
}

std::string ResolvePassword(const Path& directory, const std::string& ref) {
    auto* broker = dynamic_cast<KeyForge::IDeploymentSecretBroker*>(
        Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("keyforge"));
    KeyForge::RuntimeEnvironmentRequest request;
    request.requestorExtensionId = "corednsorchestrator";
    request.targetId = "local-service";
    request.remoteReleasePath = directory.string();
    request.secretReferences["PASSWORD"] = ref;
    if (!broker || !broker->MaterializeRemoteRuntimeEnvironment(request).accepted)
        throw std::runtime_error("Missing DNS credential.");
    const auto path = directory / ".env";
    std::string record;
    try {
        record = Private::Read(path, 530);
    } catch (...) {
        fs::remove(path);
        throw;
    }
    fs::remove(path);
    if (record.rfind("PASSWORD=", 0) != 0 || record.back() != '\n')
        throw std::runtime_error("Invalid DNS credential.");
    const auto password = record.substr(9, record.size() - 10);
    if (password.size() < 16 || password.size() > 512 ||
        password.find_first_of("\\\"$#{}'") != std::string::npos ||
        std::any_of(password.begin(), password.end(), [](unsigned char ch) { return ch < 33 || ch > 126; }))
        throw std::invalid_argument("Use a DNS password of 16 to 512 safe printable characters.");
    return password;
}

std::string Password(const Path& directory, const char* setting) {
    const auto* ref = std::getenv(setting);
    if (!ref || std::string(ref).rfind("keyforge://", 0) != 0)
        throw std::invalid_argument(std::string("Set the KeyForge reference in ") + setting + ".");
    return ResolvePassword(directory, ref);
}

std::string Identity() {
    return std::to_string(geteuid()) + ":" + std::to_string(getegid());
}

Json Role(const Path& root) {
    const auto path = root / "cluster.json";
    if (!fs::exists(path)) return Json::object();
    return Json::parse(Private::Read(path, 16384));
}

bool IsPostgres(const Json& cluster) { return cluster.value("backend", "") == "postgresql"; }

void ValidateMembership(const Json& cluster) {
    const auto name = cluster.at("namespace").get<std::string>();
    const auto host = cluster.at("host").get<std::string>();
    const auto role = cluster.at("role").get<std::string>();
    const auto port = cluster.at("port").get<unsigned>();
    const auto address = cluster.at("address").get<std::string>();
    const auto& domains = cluster.at("domains");
    const auto listener = ParsePlan(cluster.at("listener").dump());
    const bool lab = address == "127.0.0.1" && listener.bindAddress == "127.0.0.1" &&
        std::getenv("CELESTIA_LOCAL_TEST_MODE") && std::string(std::getenv("CELESTIA_LOCAL_TEST_MODE")) == "1";
    if (cluster.size() != 8 || name.empty() || name.size() > 24 ||
        name.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789") != std::string::npos ||
        host.empty() || host.size() > 253 || host.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789.-") != std::string::npos ||
        !cluster.at("port").is_number_unsigned() || cluster.at("port") > 65535 || !port ||
        (!lab && (address != "10.76.20.1" || port != 5432)) ||
        (role != "primary" && role != "replica") || !listener.zones.empty() ||
        !domains.is_array() || domains.empty() || domains.size() > 32 ||
        cluster.at("listener").at("redisCache").at("namespace") != name)
        throw std::invalid_argument("Invalid DNS PostgreSQL membership.");
    auto probe = cluster.at("listener");
    for (const auto& domain : domains)
        probe["zones"].push_back({{"name", domain}, {"records", Json::array()}});
    const auto validated = ParsePlan(probe.dump());
    for (std::size_t i = 0; i < domains.size(); ++i)
        if (validated.zones[i].name != domains[i]) throw std::invalid_argument("Use canonical DNS domains.");
}

void CheckZones(const Json& cluster, const Plan& plan) {
    auto listener = plan.specification;
    listener["zones"] = Json::array();
    if (listener != cluster.at("listener")) throw std::runtime_error("Publish only zones for the registered listener.");
    const auto& list = cluster.at("domains");
    for (const auto& zone : plan.zones)
        if (std::find(list.begin(), list.end(), zone.name) == list.end())
            throw std::runtime_error("Zone outside the approved domain list.");
}

// The CoreDNS process only ever receives the reader mount. A write credential
// exists in a separate, temporary mount for a single authorized publication.
void DatabaseFiles(const Path& dir, const Json& cluster, bool write) {
    if (cluster.at("address") != "127.0.0.1") Networking::RequireDatabaseTunnel(false);
    const auto* ca = std::getenv("CELESTIA_DNS_POSTGRES_CA");
    if (!ca || !Path(ca).is_absolute()) throw std::runtime_error("Configure CELESTIA_DNS_POSTGRES_CA.");
    auto endpoint = Json::object();
    for (const auto* key : {"namespace","host","address","port"}) endpoint[key] = cluster.at(key);
    Private::Write(dir / "postgres.json", endpoint.dump());
    Private::Write(dir / "postgres-ca.pem", Private::Read(ca, 65536));
    const auto ref = "keyforge://postgresql/dns/" + cluster.at("namespace").get<std::string>() +
        (write ? "/writer" : "/reader");
    Private::Write(dir / "postgres-password", ResolvePassword(dir, ref));
}

Json Catalog(const Path& root, const Json& cluster, const std::string& action, const Plan* input,
             std::optional<std::uint32_t> expected) {
    ValidateMembership(cluster);
    const bool write = action == "publish";
    if (write && (cluster.at("role") != "primary" || !input || !expected || *expected >= 2147483646))
        throw std::runtime_error("Only the DNS primary can publish with an expected PostgreSQL revision.");
    if (!write && action != "refresh" && action != "show" && action != "init" && action != "retry")
        throw std::invalid_argument("Expected show, refresh or retry.");
    const auto dir = Secrets(root, "catalog-" + cluster.at("namespace").get<std::string>());
    const Private::Lock stagingLock(dir);
    const auto exchange = Private::Require(dir / "exchange", true);
    const auto path = exchange / "zone.json";
    const auto privateDir = Private::Require(dir / "credentials", true);
    struct Cleanup {
        Path password;
        ~Cleanup() {
            std::error_code ignored;
            fs::remove(password, ignored);
        }
    } cleanup{privateDir / "postgres-password"};
    if (write) {
        CheckZones(cluster, *input);
        const auto generation = *expected + 1;
        auto rendered = Json::object();
        for (const auto& zone : input->zones) rendered[zone.name] = RenderZone(zone, generation);
        Private::Write(path, Json{{"revision", generation}, {"zones", input->specification.at("zones")},
                                   {"rendered", rendered}}.dump());
    } else {
        fs::remove(path);
    }
    DatabaseFiles(privateDir, cluster, write);
    const auto result = Core::LocalProcess::Run(Networking::Tool("docker"), {
        "run", "--rm", "--pull", "never", "--read-only", "--network", "host", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges:true", "--user", Identity(),
        "-v", privateDir.string() + ":/run/secrets:ro",
        "-v", exchange.string() + ":/run/snapshot" + (write ? ":ro" : ""),
        PluginImage, "catalog", write ? "publish" : "read"});
    const auto receipt = Json::parse(result.output, nullptr, false);
    if (result.exitCode || !result.error.empty() || !receipt.is_object() || !receipt.contains("revision") ||
        !receipt.at("revision").is_number_unsigned() || receipt.at("revision") > 2147483646)
        throw std::runtime_error("PostgreSQL unavailable or revision conflict. Check --coredns-sync show before retrying.");
    const auto revision = receipt.at("revision").get<std::uint32_t>();
    if (write && revision != *expected + 1) throw std::runtime_error("Unexpected PostgreSQL revision.");
    auto spec = cluster.at("listener");
    if (write) spec["zones"] = input->specification.at("zones");
    else {
        const auto data = Json::parse(Private::Read(path, 2 * 1024 * 1024), [](int depth, Json::parse_event_t, Json&) {
            if (depth > 8) throw std::invalid_argument("Invalid PostgreSQL catalog.");
            return true;
        });
        if (data.at("revision") != revision) throw std::runtime_error("Inconsistent PostgreSQL snapshot.");
        spec["zones"] = data.at("zones");
    }
    const auto checked = ParsePlan(spec.dump());
    CheckZones(cluster, checked);
    const auto active = fs::exists(root / "Corefile") ? Show(root, "active").at("revision").get<std::uint32_t>() : 0u;
    if (revision < active) throw std::runtime_error("PostgreSQL revision regressed.");
    if (action == "show")
        return {{"revision", revision}, {"zones", spec.at("zones")}, {"active", active}};
    if (revision) {
        try {
            ApplyReplica(root, checked, revision);
        } catch (const std::exception&) {
            throw std::runtime_error("PostgreSQL revision " + std::to_string(revision) +
                " exists. Check local configuration and run --coredns-sync refresh.");
        }
    }
    return {{"revision", revision}, {"backend", "postgresql"}, {"status", revision == 0 ? "empty" :
        (revision == active ? "unchanged" : "active")}};
}

Json Transfer(const Path& root, const Json& cluster) {
    const bool primary = cluster.at("role") == "primary";
    const auto scope = cluster.at("namespace").get<std::string>();
    const auto host = cluster.at("host").get<std::string>();
    const auto* ca = std::getenv("CELESTIA_DNS_REDIS_CA");
    const auto endpoint = (host == "127.0.0.1" && !(ca && *ca) ? "" : "tls://") + host + ":" + cluster.at("port").dump();
    const auto current = fs::exists(root / "Corefile") ? Show(root, "active") : Json{{"revision", 0}};
    const auto revision = current.at("revision").get<std::uint32_t>();
    const auto stage = Secrets(root, "snapshot-" + scope + (primary ? "-push" : "-pull"));
    const Private::Lock stagingLock(stage);
    const auto exchange = Private::Require(stage / "exchange", true);
    const auto file = exchange / "zone.json";
    if (primary) {
        const Json snapshot{{"schema_version", 1}, {"namespace", scope}, {"revision", revision},
                            {"zones", current.at("specification").at("zones")}};
        Private::Write(file, snapshot.dump());
    }
    const auto secret = stage / "password";
    struct TemporaryPassword {
        const Path& file;
        ~TemporaryPassword() {
            std::error_code ignored;
            fs::remove(file, ignored);
        }
    } cleanup{secret};
    Private::Write(secret, Password(stage, "CELESTIA_DNS_SYNC_PASSWORD"));
    std::vector<std::string> args{"run", "--rm", "--pull", "never", "--read-only", "--network", "host",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true", "--user", Identity(),
        "-v", secret.string() + ":/run/secrets/redis-password:ro",
        "-v", exchange.string() + ":/run/snapshot" + (primary ? ":ro" : "")};
    if (ca && *ca) {
        Private::Write(stage / "ca.pem", Private::Read(ca, 65536));
        args.insert(args.end(), {"-v", (stage / "ca.pem").string() + ":/run/secrets/redis-ca.pem:ro"});
    }
    args.insert(args.end(), {PluginImage, "snapshot", primary ? "push" : "pull", endpoint,
                             cluster.at("username").get<std::string>(), scope, std::to_string(revision)});
    const auto result = Core::LocalProcess::Run(Networking::Tool("docker"), args);
    const auto receipt = Json::parse(result.output, nullptr, false);
    if (result.exitCode || !result.error.empty() || !receipt.is_object() || !receipt.contains("revision") ||
        !receipt.at("revision").is_number_unsigned() || receipt.at("revision") > 2147483646)
        throw std::runtime_error(primary ? "Local revision active, Redis publication pending. Retry --coredns-sync retry."
                                         : "Snapshot unavailable or stale. Retaining local zone files.");
    if (!primary) {
        const auto snapshot = Json::parse(Private::Read(file, 2 * 1024 * 1024), [](int depth, Json::parse_event_t, Json&) {
            if (depth > 8) throw std::runtime_error("Invalid DNS snapshot.");
            return true;
        });
        if (!snapshot.is_object() || snapshot.size() != 4 || snapshot.at("schema_version") != 1 ||
            snapshot.at("namespace") != scope || snapshot.at("revision") != receipt.at("revision"))
            throw std::runtime_error("Inconsistent DNS snapshot.");
        auto spec = cluster.at("listener");
        spec["zones"] = snapshot.at("zones");
        const auto incoming = receipt.at("revision").get<std::uint32_t>();
        ApplyReplica(root, ParsePlan(spec.dump()), incoming);
    }
    return receipt;
}
} // namespace

void ConfigureCache(const Path& root, const Json& spec, const std::string& project, Json& services) {
    const auto& zones = spec.at("zones");
    const bool geo = std::any_of(zones.begin(), zones.end(), [](const auto& z) { return z.contains("geoDNS"); });
    if (!geo && !spec.contains("redisCache") && !spec.contains("rrl") && !spec.contains("dnsOverTls") &&
        !spec.contains("telemetry")) return;
    auto& dns = services.at("dns");
    dns["image"] = PluginImage;
    dns["pull_policy"] = "never";
    const Path leases = "/run/celestia-dns-edge";
    if (geo || fs::exists(leases)) {
        if (fs::is_symlink(leases) || !fs::is_directory(leases))
            throw std::runtime_error("Prepare the DNS edge health directory before enabling GeoDNS.");
        dns["volumes"].push_back(leases.string() + ":" + leases.string() + ":ro");
    }
    if (spec.contains("dnsOverTls")) {
        auto* forge = dynamic_cast<KeyForge::ICertificateProvider*>(
            Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("keyforge"));
        if (!forge) throw std::runtime_error("KeyForge required for DNS over TLS.");
        const auto pair = forge->EnsureCertificate("internal", spec.at("dnsOverTls").at("hostname"));
        const auto ca = Private::Require(Private::Root("KEYFORGE_PKI_ROOT") / "authority") / "ca.pem";
        for (const auto& [from, to] : std::map<std::string,std::string>{{pair.chain,"chain"},{pair.key,"key"},{ca.string(),"ca"}})
            dns["volumes"].push_back(from + ":/run/secrets/dot-" + to + ".pem:ro");
    }
    if (!spec.contains("redisCache")) return;
    const auto& cache = spec.at("redisCache");
    const auto directory = Secrets(root, project);
    const auto cluster = Role(root);
    if (IsPostgres(cluster)) {
        ValidateMembership(cluster);
        DatabaseFiles(directory, cluster, false);
        for (const std::string name : {"postgres-password", "postgres.json", "postgres-ca.pem"})
            dns["volumes"].push_back((directory / name).string() + ":/run/secrets/" + name + ":ro");
    }
    const auto password = Password(directory, "CELESTIA_DNS_REDIS_PASSWORD");
    Private::Write(directory / "cache-password", password);
    dns["volumes"].push_back((directory / "cache-password").string() + ":/run/secrets/redis-password:ro");
    if (cache.contains("host")) {
        if (cache.value("usePrivateCA", false)) {
            const auto* ca = std::getenv("CELESTIA_DNS_REDIS_CA");
            if (!ca || !*ca) throw std::runtime_error("Missing CELESTIA_DNS_REDIS_CA.");
            Private::Write(directory / "ca.pem", Private::Read(ca, 65536));
            dns["volumes"].push_back((directory / "ca.pem").string() + ":/run/secrets/redis-ca.pem:ro");
        }
        return;
    }
    // A disposable, bounded loopback cache. Shared snapshots always use
    // an independently provisioned Redis ACL and persistence policy.
    const auto config = directory / "redis.conf";
    Private::Write(config, "bind 127.0.0.1\nport " + cache.at("port").dump() + "\nsave \"\"\nappendonly no\nmaxmemory 128mb\nmaxmemory-policy allkeys-lru\nrequirepass " + password + "\n");
    services["cache"] = {
        {"image", "redis:7-alpine@sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe"},
        {"entrypoint", {"redis-server", "/run/redis.conf"}}, {"restart", "unless-stopped"},
        {"user", Identity()}, {"read_only", true}, {"cap_drop", {"ALL"}}, {"tmpfs", {"/data"}},
        {"network_mode", "host"},
        {"volumes", {config.string() + ":/run/redis.conf:ro"}}
    };
    dns["depends_on"] = {"cache"};
}

void RequireLocalWriter(const Path& root, const Plan*) {
    if (Role(root).value("role", "") == "replica")
        throw std::runtime_error("Replica is read-only. Send edits to the primary.");
    if (IsPostgres(Role(root)))
        throw std::runtime_error("Use --coredns-publish with the PostgreSQL revision.");
    if (fs::exists(root / "attachment.json"))
        throw std::runtime_error("Legacy attachment. Migrate the reviewed zones into a fresh PostgreSQL runtime.");

}

Json Distribute(const Path& root, Json result) {
    const auto role = Role(root);
    if (!role.empty()) result["redis"] = Transfer(root, role);
    return result;
}

Json Join(const Path& root, const Path& configuration) {
    const auto config = Json::parse(Private::Read(configuration, 16384), [](int depth, Json::parse_event_t, Json&) {
        if (depth > 8) throw std::invalid_argument("Invalid DNS binding.");
        return true;
    });
    if (fs::exists(root / "attachment.json"))
        throw std::runtime_error("Use a fresh runtime for PostgreSQL migration.");
    if (IsPostgres(config)) {
        ValidateMembership(config);
        const auto existing = Role(root);
        if ((!existing.empty() && existing != config) || (existing.empty() && fs::exists(root / "Corefile")))
            throw std::runtime_error("Use a fresh runtime for a new PostgreSQL membership.");
        Private::Write(root / "cluster.json", config.dump());
        return Catalog(root, config, "init", nullptr, {});
    }
    const auto role = config.at("role").get<std::string>();
    if ((role != "primary" && role != "replica") || !config.contains("host") ||
        !config.contains("username") || config.size() != (role == "primary" ? 5 : 6))
        throw std::invalid_argument("Expected a primary or replica Redis binding.");
    auto transport = config;
    transport.erase("role");
    transport.erase("listener");
    // Run the same hostname, port, user and namespace validation as the cache.
    ParsePlan(Json{{"schema_version", 1}, {"bindAddress", "127.0.0.1"}, {"listenPort", 10553},
                   {"zones", Json::array()}, {"redisCache", transport}}.dump());
    const auto existing = Role(root);
    if (!existing.empty() && existing != config) throw std::runtime_error("Refusing to replace DNS membership.");
    if (role == "primary") {
        Show(root, "active");
    } else {
        const auto listener = ParsePlan(config.at("listener").dump());
        if (!listener.zones.empty() || (existing.empty() && fs::exists(root / "Corefile")) || fs::exists(root / "attachment.json"))
            throw std::runtime_error("Use an empty runtime and listener on a new replica.");
    }
    Private::Write(root / "cluster.json", config.dump());
    return Transfer(root, config);
}

Json Sync(const Path& root, const std::string& action, const Plan* plan, std::optional<std::uint32_t> expected) {
    const auto role = Role(root);
    if (action == "init") {
        const auto* file = std::getenv("CELESTIA_DNS_BINDING");
        if (!file || !Path(file).is_absolute()) throw std::runtime_error("Configure CELESTIA_DNS_BINDING.");
        return Join(root, file);
    }
    if (IsPostgres(role)) return Catalog(root, role, action, plan, expected);
    if (fs::exists(root / "attachment.json"))
        throw std::runtime_error("Legacy attachment. Migrate to PostgreSQL first.");
    if (!role.empty() && (action == "refresh" || (action == "retry" && role.at("role") == "primary")))
        return Transfer(root, role);
    throw std::invalid_argument("Join a PostgreSQL membership before publishing DNS zones.");
}
} // namespace NovaCoreDNS
#endif
