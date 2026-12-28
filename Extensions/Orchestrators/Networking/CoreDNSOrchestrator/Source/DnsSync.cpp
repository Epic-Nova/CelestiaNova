#include "DnsSync.h"

#ifndef _WIN32
#include "../../Compose.h"
#include "Core/ExtensionRegistry.h"
#include "KeyForgeDeploymentContracts.h"

#include <algorithm>
#include <fstream>

namespace NovaCoreDNS {
Json Attachments(const Path&, const std::string&, const Plan*, std::optional<std::uint32_t>);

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

std::string Password(const Path& directory, const char* setting) {
    const auto* ref = std::getenv(setting);
    if (!ref || std::string(ref).rfind("keyforge://", 0) != 0)
        throw std::invalid_argument(std::string("Set the KeyForge reference in ") + setting + ".");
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
        throw std::invalid_argument("Use a Redis password of 16 to 512 safe printable characters.");
    return password;
}

std::string Identity() {
    return std::to_string(geteuid()) + ":" + std::to_string(getegid());
}

Json Role(const Path& root) {
    const auto path = root / "cluster.json";
    if (!fs::exists(path)) return Json::object();
    return Json::parse(Private::Read(path, 16384));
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
    if (!spec.contains("redisCache") && !spec.contains("rrl")) return;
    auto& dns = services.at("dns");
    dns["image"] = PluginImage;
    dns["pull_policy"] = "never";
    if (!spec.contains("redisCache")) return;
    const auto& cache = spec.at("redisCache");
    const auto directory = Secrets(root, project);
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

void RequireLocalWriter(const Path& root, const Plan* local) {
    if (Role(root).value("role", "") == "replica")
        throw std::runtime_error("Replica is read-only. Send edits to the primary.");
    if (std::filesystem::exists(root / "attachment.json")) {
        if (local) {
            auto current = Show(root, "active").at("specification");
            if (current != local->specification) {
                for (const auto* key : {"redisCache", "rrl"}) {
                    current.erase(key);
                    if (local->specification.contains(key)) current[key] = local->specification.at(key);
                }
                if (current == local->specification) return;
            }
        }
        throw std::runtime_error("The primary uses Auth. Use --coredns-publish with the attachment generation.");
    }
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
    if (role.value("role", "") == "replica") {
        if (action != "refresh") throw std::runtime_error("Read-only replica. Use the primary.");
        return Transfer(root, role);
    }
    if (action == "retry" || (action == "refresh" && !role.empty() && !fs::exists(root / "attachment.json") &&
                              !std::getenv("CELESTIA_DNS_BINDING"))) {
        if (role.empty()) throw std::runtime_error("No configured Redis publisher.");
        return Transfer(root, role);
    }
    if (action != "show" && action != "refresh" && action != "init" && !(action == "publish" && plan))
        throw std::invalid_argument("Expected init, show, refresh or retry.");
    auto result = Attachments(root, action, plan, expected);
    if (action == "publish" || action == "refresh") return Distribute(root, std::move(result));
    return result;
}
} // namespace NovaCoreDNS
#endif
