#include "StalwartOrchestrator.h"
#include "MailAdmin.h"

#include "Core/ExtensionRegistry.h"
#include "Core/ProgressTracker.h"
#include "json.hpp"

#include <algorithm>
#include <iostream>
#include <stdexcept>

#ifndef _WIN32
#include "../../Compose.h"
#include "../../Setup.h"
#include "CertificateProvider.h"
#include "KeyForgeDeploymentContracts.h"
#include "TunnelProvider.h"
#include "PostgreSQLProvider.h"

#include <arpa/inet.h>
#include <charconv>
#include <fstream>
#include <set>
#endif

namespace {
constexpr auto ExtensionId = "stalwartorchestrator";
using Json = nlohmann::json;

#ifndef _WIN32
namespace fs = std::filesystem;
namespace Private = Core::PrivateDirectory;
constexpr int MailPorts[] = {25, 465, 587, 143, 993, 110, 995, 4190};

std::string Setting(const char* key) {
    const auto* value = std::getenv(key);
    return value ? value : "";
}

void Identifier(const std::string& value) {
    if (value.empty() || value.size() > 32 || value.front() == '-' ||
        value.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789-") != std::string::npos)
        throw std::invalid_argument("Expected a lowercase profile, role or cluster identifier.");
}

template<class T>
T& Provider(const std::string& id) {
    auto* provider = dynamic_cast<T*>(Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance(id));
    if (!provider) throw std::runtime_error(id + " provider unavailable.");
    return *provider;
}

std::string Asset(const char* extension, const fs::path& relative) {
    const auto descriptor = Core::ExtensionRegistry::Instance().GetExtensionDescriptorPath(extension);
    if (descriptor.empty()) throw std::runtime_error("Missing deployment assets.");
    const auto file = fs::path(descriptor).parent_path() / "Content" / relative;
    std::ifstream input(file, std::ios::binary);
    if (!input) throw std::runtime_error("Missing deployment asset.");
    return {std::istreambuf_iterator<char>(input), {}};
}

struct Node {
    explicit Node(std::string name) : profile(std::move(name)) {}
    std::string profile;
    std::string host;
    std::string bind = Setting("STALWART_MAIL_ADDRESS");
    std::string cluster = Setting("STALWART_CLUSTER");
    std::string registry = Setting("STALWART_REGISTRY");
    std::string databaseNetwork;
    std::string role = Setting("STALWART_ROLE");
    std::string shard = Setting("STALWART_PUSH_SHARD");
    std::string mailTls = Setting("STALWART_MAIL_TLS");
    WireGuard::Tunnel tunnel;
    std::vector<std::string> additionalPeers;

    void Validate() const {
        in_addr address{};
        if (inet_pton(AF_INET, bind.c_str(), &address) != 1 || (ntohl(address.s_addr) >> 28) >= 14)
            throw std::invalid_argument("STALWART_MAIL_ADDRESS must explicitly identify an IPv4 listener.");
        if (!mailTls.empty() && mailTls != "public" && mailTls != "native")
            throw std::invalid_argument("STALWART_MAIL_TLS must be native or public.");
        if (registry != "native" && registry != "managed" && registry != "standalone" && registry != "external")
            throw std::invalid_argument("STALWART_REGISTRY must be native, managed, standalone or external.");
        if ((registry == "standalone") != cluster.empty())
            throw std::invalid_argument("Only shared registries require a cluster ID.");
        if (cluster.empty() && (!role.empty() || !shard.empty()))
            throw std::invalid_argument("Cluster settings require a shared registry.");
        if (!cluster.empty()) Identifier(cluster);
        if (!role.empty()) Identifier(role);
        if (!shard.empty()) {
            std::uint32_t number = 0;
            const auto parsed = std::from_chars(shard.data(), shard.data() + shard.size(), number);
            if (parsed.ec != std::errc{} || parsed.ptr != shard.data() + shard.size() || !number)
                throw std::invalid_argument("Invalid push shard.");
        }
    }

    Json Describe() const {
        // Classification describes the intended audience. Loopback-only
        // deployments must never be advertised as internet reachable.
        const bool local = bind.rfind("127.", 0) == 0;
        Json endpoints{{"internal", Json::array({{{"address", tunnel.address}, {"hostname", host},
                        {"protocol", "tcp"}, {"ports", {80, 443}}, {"requiresVpn", true}}})},
                       {"public", Json::array()}, {"local", Json::array()}};
        auto& mail = endpoints[local ? "local" : "public"];
        mail.push_back({{"address", bind}, {"hostname", host}, {"protocol", "tcp"},
                        {"ports", MailPorts}, {"requiresVpn", false}});
        mail.push_back({{"address", bind}, {"hostname", host}, {"protocol", "udp"},
                        {"ports", {tunnel.port}}, {"requiresVpn", false}});
        return {{"profile", profile}, {"hostname", host}, {"cluster", cluster}, {"registry", registry},
            {"endpoints", endpoints}, {"role", role}, {"pushShard", shard},
            {"mailTls", mailTls.empty() ? "native" : mailTls}, {"mailAddress", bind}, {"mailPorts", MailPorts}, {"panel", "https://" + host + "/admin/"},
            {"wireguard", {{"address", tunnel.address}, {"peer", tunnel.peer}, {"additionalPeers", additionalPeers},
                           {"udpPort", tunnel.port}}}};
    }
};

// A single inventory is shared by the hosts of one mail domain. Never reuse
// a number on stop, and never let a redeploy silently switch registry.
void Allocate(const fs::path& inventory, const fs::path& mail, Node& node, bool commit, bool registryOnly) {
    const auto& profile = node.profile;
    const Private::Lock lock(inventory);
    const auto path = inventory / "nodes.json";
    auto nodes = fs::exists(path) ? Json::parse(Private::Read(path)) : Json::object();
    if (!nodes.is_object() || nodes.size() > 4096) throw std::runtime_error("Invalid mail inventory.");
    std::set<unsigned> allocated;
    std::set<std::string> managed;
    std::set<std::string> native;
    for (const auto& entry : nodes.items()) {
        Identifier(entry.key());
        const auto& id = entry.value().at("id");
        if (!id.is_number_unsigned() || id < 1 || id > 4096 || !allocated.insert(id.get<unsigned>()).second)
            throw std::runtime_error("Conflicting mail inventory.");
        if (entry.value().value("registry", "") == "managed")
            managed.insert(entry.value().at("cluster").get<std::string>());
        if (entry.value().value("registry", "") == "native")
            native.insert(entry.value().at("cluster").get<std::string>());
    }
    const bool saved = nodes.contains(profile);
    if (saved) {
        const auto& record = nodes.at(profile);
        const auto group = record.at("cluster").get<std::string>();
        const auto mode = record.value("registry", group.empty() ? "standalone" : "external");
        if (node.registry.empty()) node.registry = mode;
        if (node.cluster.empty()) node.cluster = group;
        if (node.registry != mode || node.cluster != group)
            throw std::runtime_error("Cannot switch a deployed mail registry.");
    } else {
        if (node.registry.empty() && !native.empty() && (node.cluster.empty() || native.count(node.cluster))) {
            if (node.cluster.empty() && !managed.empty()) throw std::invalid_argument("Select STALWART_REGISTRY.");
            node.registry = "native";
        }
        if (node.registry == "native" && node.cluster.empty()) {
            if (native.size() > 1) throw std::invalid_argument("Select STALWART_CLUSTER.");
            node.cluster = native.empty() ? "staging" : *native.begin();
        }
        if (node.registry.empty()) {
            if (!node.cluster.empty()) node.registry = managed.count(node.cluster) ? "managed" : "external";
            else node.registry = managed.empty() ? "standalone" : "managed";
        }
        if (node.registry == "managed" && node.cluster.empty()) {
            if (managed.size() > 1) throw std::invalid_argument("Select STALWART_CLUSTER for this mail profile.");
            node.cluster = managed.empty() ? "mail" : *managed.begin();
        }
    }
    node.Validate();
    if (node.registry == "managed" && inventory != mail)
        throw std::invalid_argument("Managed PostgreSQL requires a local inventory. Use an external registry across Docker hosts.");
    if (registryOnly && node.registry != "managed" && node.registry != "native")
        throw std::invalid_argument("Registry startup requires a managed or native Stalwart profile.");
    if (!saved) {
        const auto next = allocated.empty() ? 1 : *allocated.rbegin() + 1;
        if (next > 4096) throw std::runtime_error("Mail server inventory full.");
        nodes[profile] = {{"id", next}, {"cluster", node.cluster}, {"registry", node.registry}};
        if (commit) Private::Write(path, nodes.dump());
    }
    node.host = "mlsrv" + std::to_string(nodes.at(profile).at("id").get<unsigned>()) + ".epicnova.net";
}

Json SetupMail(const std::string& profile, const std::string& depth) {
    using Setup = Networking::Setup;
    Identifier(profile);
    Setup setup(ExtensionId, profile, depth);
    const auto mail = Private::Require(Private::Root("CELESTIA_RUNTIME_ROOT") / "stalwart", true);
    const auto inventory = Setting("STALWART_INVENTORY").empty() ? mail : Private::Root("STALWART_INVENTORY");
    Node node(profile);
    node.registry = "native";
    if (!Setting("STALWART_REGISTRY").empty() && Setting("STALWART_REGISTRY") != "native")
        throw std::invalid_argument("The staging wizard uses the native registry. Use --stalwart-plan for other modes.");
    node.bind = "127.0.0.1";
    Allocate(inventory, mail, node, false, false);
    const auto label = node.host.substr(0, node.host.find('.'));
    const auto offset = std::stoul(label.substr(5)) - 1;
    const auto subnet = "10." + std::to_string(72 + (30 + offset) / 256) + "." +
        std::to_string((30 + offset) % 256) + ".";
    node.bind = setup.Value("STALWART_MAIL_ADDRESS", "Mail listener IPv4", "127.0.0.1", 1);
    const auto peer = setup.Value("WIREGUARD_PEER_PUBLIC_KEY", "Operator WireGuard public key", "", 1);
    if (!peer.empty() && (peer.size() != 44 || peer.back() != '=' ||
        peer.substr(0, 43).find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789+/") != std::string::npos))
        throw std::invalid_argument("Invalid WireGuard public key.");
    node.cluster = setup.Value("STALWART_CLUSTER", "Mail cluster", node.cluster, 2, true);
    Setup::Label(node.cluster);
    node.mailTls = setup.Value("STALWART_MAIL_TLS", "Mail certificates (public/native)", "public", 2, true);
    const auto db = setup.Value("STALWART_DATABASE_HOST", "PostgreSQL writer", "pg." + node.cluster + ".epicnova.net", 2, true);
    const auto redis = setup.Value("STALWART_REDIS_HOST", "Private coordinator", "mail-redis." + node.cluster + ".epicnova.net", 2, true);
    Setup::Host(db);
    Setup::Host(redis);
    setup.Value("WIREGUARD_ADDRESS", "Local VPN address", subnet + "1/30", 3);
    setup.Value("WIREGUARD_PEER_ADDRESS", "Operator VPN address", subnet + "2", 3);
    setup.Port("WIREGUARD_LISTEN_PORT", "WireGuard UDP port", 51820 + offset, 3);
    node.Validate();
    const auto preview = node.host;
    Allocate(inventory, mail, node, false, false);
    if (node.host != preview) throw std::runtime_error("Mail inventory changed. Repeat setup.");
    setup.context["derived"] = {{"hostname", node.host}, {"STALWART_REGISTRY", "native"},
        {"needsPeerKey", peer.empty()}, {"reservation", false},
        {"seed", {{"service", "mail"}, {"cluster", node.cluster}, {"host", db}, {"redisHost", redis}}},
        {"tunnelSeed", {{"service", "wireguard"}, {"cluster", label}}}};
    setup.context["secretRefs"] = {{"WIREGUARD_PRIVATE_KEY", "keyforge://wireguard/" + label},
        {"registry", "keyforge://stalwart/registry/" + node.cluster}};
    return setup.context;
}

std::string Materialize(const fs::path& directory, const std::string& key, const std::string& reference) {
    const auto input = Private::Require(directory / "input", true);
    KeyForge::RuntimeEnvironmentRequest request;
    request.requestorExtensionId = ExtensionId;
    request.targetId = "local-service";
    request.remoteReleasePath = input.string();
    request.secretReferences[key] = reference;
    if (!Provider<KeyForge::IDeploymentSecretBroker>("keyforge").MaterializeRemoteRuntimeEnvironment(request).accepted)
        throw std::runtime_error("Missing KeyForge mail bootstrap or registry credential.");
    const auto source = input / ".env";
    std::string content;
    try {
        content = Private::Read(source, 65536);
    } catch (...) {
        fs::remove(source);
        throw;
    }
    fs::remove(source);
    if (content.rfind(key + "=", 0) != 0 || content.find('\n') != content.size() - 1)
        throw std::runtime_error("Invalid protected mail credential.");
    return content;
}

void Deliver(const Node& node, const fs::path& directory) {
    const bool shared = !node.cluster.empty();
    const auto content = shared
        ? Materialize(directory, "REGISTRY", "keyforge://stalwart/registry/" + node.cluster)
        : Materialize(directory, "BOOTSTRAP", "keyforge://stalwart/bootstrap/" + node.profile);
    if (shared) {
        const auto registry = Json::parse(content.substr(9), nullptr, false);
        if (!registry.is_object() || !registry.contains("@type") ||
            (registry["@type"] != "PostgreSql" && registry["@type"] != "MySql" && registry["@type"] != "FoundationDb"))
            throw std::invalid_argument("Expected a shared Stalwart 1.4 data store configuration.");
    } else if (content.size() < 10 + 24 + 1 || content.size() > 10 + 512 + 1 ||
               content.find_first_of(" \t\r") != std::string::npos) {
        throw std::invalid_argument("Use a 24 to 512 character bootstrap password without whitespace.");
    }
    Private::Write(directory / "credential", content);
}

std::string CoordinatorProject(const std::string& cluster) { return "celestia-mail-cache-" + cluster; }

void Coordinator(const Node& node, const fs::path& directory, bool start) {
    const auto line = Materialize(directory, "TOKEN", "keyforge://stalwart/coordinator/" + node.cluster);
    const auto token = line.substr(6, line.size() - 7);
    if (token.size() < 32 || token.size() > 256 ||
        token.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-") != std::string::npos)
        throw std::invalid_argument("Use a separate 32 to 256 character base64url or hex mail coordinator password.");
    const auto file = directory / "coordinator";
    if (!fs::exists(file)) Private::Write(file, token + "\n");
    else if (Private::Read(file) != token + "\n")
        throw std::runtime_error("Changing a live coordinator password requires explicit rotation.");
    Private::Write(directory / "start-coordinator", Asset(ExtensionId, "start-coordinator"));
    const Json service{
        {"image", "redis:7-alpine"}, {"restart", "unless-stopped"}, {"read_only", true},
        {"entrypoint", {"/bin/sh", "/run/start-coordinator"}},
        {"tmpfs", {"/run/private:mode=0700,noexec,nosuid,nodev", "/data:noexec,nosuid,nodev"}},
        {"volumes", {(directory / "start-coordinator").string() + ":/run/start-coordinator:ro",
                     file.string() + ":/run/keyforge/coordinator:ro"}},
        {"healthcheck", {{"test", {"CMD", "/bin/sh", "/run/start-coordinator", "probe"}},
                         {"interval", "3s"}, {"timeout", "3s"}, {"retries", 10}}}
    };
    const Json manifest{{"services", {{"coordinator", service}}},
        {"networks", {{"default", {{"external", true}, {"name", node.databaseNetwork}}}}}};
    Private::Write(directory / "compose.json", manifest.dump(2));
    if (!start) return;
    auto args = Networking::ComposeArguments(directory, CoordinatorProject(node.cluster));
    args.insert(args.end(), {"up", "-d", "--wait", "--wait-timeout", "90", "--no-recreate"});
    Core::LocalProcess::Options options;
    options.timeout = std::chrono::minutes(3);
    options.workingDirectory = directory.string();
    const auto result = Core::LocalProcess::Run(Networking::Tool("docker"), args, options);
    if (result.exitCode || !result.error.empty())
        throw std::runtime_error("Private Stalwart Redis coordinator did not reach readiness.");
}

Json BootstrapRequest(const Node& node, const fs::path& directory, bool coordinate) {
    const auto output = Private::Require(directory / (coordinate ? "coordinate" : "bootstrap"), true);
    const auto response = output / "response";
    if (!fs::exists(response)) {
        const auto auth = directory / "auth";
        if (coordinate) {
            const auto login = Json::parse(Private::Read(directory / "admin.json"), nullptr, false);
            if (!login.is_object() || !login.contains("secret") || !login.at("secret").is_string())
                throw std::runtime_error("Missing initial mail administrator.");
            const auto& password = login.at("secret").get_ref<const std::string&>();
            if (password.empty() || password.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789") != std::string::npos)
                throw std::runtime_error("Invalid initial mail administrator.");
            Private::Write(auth, "user = \"admin@epicnova.net:" + password + "\"\n");
        }
        Private::Write(directory / "bootstrap-registry", Asset(ExtensionId, "bootstrap-registry"));
        Core::LocalProcess::Options options;
        options.timeout = std::chrono::minutes(4);
        options.workingDirectory = directory.string();
        std::vector<std::string> args{
            "run", "--rm", "--log-driver", "none", "--network", node.registry == "native" ? "bridge" : node.databaseNetwork,
            "--read-only", "--tmpfs", "/tmp:mode=1777,noexec,nosuid,nodev", "--user", "0:0",
            "-v", (directory / "credential").string() + ":/run/keyforge/registry:ro",
            "-v", coordinate ? auth.string() + ":/run/keyforge/auth:ro"
                             : (directory / "coordinator").string() + ":/run/keyforge/coordinator:ro",
            "-v", (directory / "bootstrap-registry").string() + ":/run/bootstrap:ro",
            "-v", output.string() + ":/output",
            "-e", "STALWART_RECOVERY_MODE_BIND=127.0.0.1", "-e", "STALWART_HOSTNAME=" + node.host,
            "--entrypoint", "/bin/sh", "stalwartlabs/stalwart:v1.4.0", "/run/bootstrap",
            coordinate ? "coordinate" : "bootstrap"
        };
        if (node.registry == "native") {
            const auto db = Json::parse(Private::Read(directory / "credential").substr(9));
            args.insert(args.begin()+1, {"--add-host",db.at("host").get<std::string>() + ":10.76.10.1"});
        }
        const auto result = Core::LocalProcess::Run(Networking::Tool("docker"), args, options);
        if (coordinate) fs::remove(auth);
        if (result.exitCode || !result.error.empty())
            throw std::runtime_error("Isolated Stalwart setup failed. Check image availability and database connectivity.");
    }
    const auto result = Json::parse(Private::Read(response), nullptr, false);
    try {
        const auto& method = result.at("methodResponses").at(0);
        if (method.at(0) == (coordinate ? "x:Coordinator/set" : "x:Bootstrap/set"))
            return method.at(1).at("updated").at("singleton");
    } catch (const Json::exception&) {
        // Never forward registry payloads or credentials to the CLI.
    }
    fs::remove(response);
    throw std::runtime_error(coordinate ? "Stalwart rejected Redis coordination."
                                        : "Stalwart rejected database initialization. Check for an existing registry.");
}

// Bootstrap exclusively through Stalwart's native JMAP method. This ensures
// the application initializes its own schema, first domain and administrator.
void Bootstrap(const Node& node, const fs::path& directory) {
    const auto ready = directory / "initialized";
    if (fs::exists(ready)) {
        if (Private::Read(ready) != node.databaseNetwork)
            throw std::runtime_error("Managed mail registry identity mismatch.");
        return;
    }
    const auto admin = directory / "admin.json";
    if (!fs::exists(admin)) {
        const auto login = BootstrapRequest(node, directory, false);
        if (!login.is_object() || !login.contains("username") || login.at("username") != "admin@epicnova.net" ||
            !login.contains("secret") || !login.at("secret").is_string())
            throw std::runtime_error("Unexpected mail administrator response.");
        Private::Write(admin, Json{{"username", login.at("username")}, {"secret", login.at("secret")}}.dump());
    }
    fs::remove(directory / "bootstrap" / "response");
    BootstrapRequest(node, directory, true);
    Private::Write(ready, node.databaseNetwork);
    fs::remove(directory / "coordinate" / "response");
}


void NativeRegistry(const Node& node, const fs::path& directory, const fs::path& root, bool initialize) {
    // A native writer lives on the private network. No database or Redis
    // service is provisioned in Compose. Only the first operator initializes.
    const auto groups = Private::Require(root / "stalwart-native", true);
    const auto group = Private::Require(groups / node.cluster, true);
    const Private::Lock lock(group);
    const auto line = Materialize(group, "REGISTRY", "keyforge://stalwart/registry/" + node.cluster);
    const auto config = Json::parse(line.substr(9), nullptr, false);
    if (!config.is_object() || config.value("@type", "") != "PostgreSql" ||
        !config.value("useTls", false) || config.value("allowInvalidCerts", true) ||
        !config.at("tlsSettings").value("verifyHostname", false) ||
        config.value("port", 0) != 5432 || config.value("database", "") != "nova_mail_" + node.cluster ||
        config.value("authUsername", "") != "nova_mail_" + node.cluster ||
        (!Setting("STALWART_DATABASE_HOST").empty() && config.at("host") != Setting("STALWART_DATABASE_HOST")))
        throw std::runtime_error("Expected a matching native PostgreSQL seed with verified TLS.");
    Networking::Setup::Host(config.at("host"));
    const auto stable = [&](const fs::path& path, const std::string& value) {
        if (!fs::exists(path)) Private::Write(path, value);
        else if (Private::Read(path) != value) throw std::runtime_error("Refusing to replace an existing native registry.");
    };
    stable(group / "credential", line);
    if (initialize) {
        const auto token = Materialize(group, "URL", "keyforge://stalwart/coordinator-url/" + node.cluster);
        const auto url = token.substr(4, token.size()-5);
        constexpr std::string_view prefix = "rediss://:";
        const auto at = url.find('@');
        if (url.rfind(prefix, 0) || at != prefix.size() + 64 || url.size() <= at + 7 ||
            url.substr(url.size()-6) != ":6380/" ||
            url.substr(prefix.size(), 64).find_first_not_of("0123456789abcdef") != std::string::npos)
            throw std::runtime_error("Invalid private coordinator URL.");
        const auto redis = url.substr(at+1, url.size()-at-7);
        Networking::Setup::Host(redis);
        if (!Setting("STALWART_REDIS_HOST").empty() && redis != Setting("STALWART_REDIS_HOST"))
            throw std::runtime_error("Unexpected coordinator endpoint.");
        stable(group / "coordinator", url + "\n");
        auto bootstrap = node;
        bootstrap.databaseNetwork = "native-" + node.cluster;
        Bootstrap(bootstrap, group);
    }
    stable(directory / "credential", line);
}

void ManagedRegistry(Node& node, const fs::path& directory, const fs::path& root, bool start) {
    const auto clusters = Private::Require(root / "stalwart-registry", true);
    const auto group = Private::Require(clusters / node.cluster, true);
    const Private::Lock lock(group);
    const auto database = Provider<PostgreSQL::IPostgreSQLProvider>("postgresqlorchestrator")
                              .PreparePostgreSQL("mail-" + node.cluster, start);
    node.databaseNetwork = database.network;
    const auto line = Materialize(group, "APPLICATION", database.passwordReference);
    const auto password = line.substr(12, line.size() - 13);
    const Json settings{{"@type", "PostgreSql"}, {"database", database.database}, {"host", database.host},
        {"port", 5432}, {"authUsername", database.user}, {"useTls", false},
        {"authSecret", {{"@type", "Value"}, {"secret", password}}}};
    const auto credential = "REGISTRY=" + settings.dump() + '\n';
    const auto target = group / "credential";
    if (!fs::exists(target)) Private::Write(target, credential);
    else if (Private::Read(target) != credential)
        throw std::runtime_error("Managed mail registry credentials changed. Rotate explicitly.");
    Coordinator(node, group, start);
    if (start) Bootstrap(node, group);
    Private::Write(directory / "credential", credential);
}


std::string Proxy(const Node& node) {
    const auto& ip = node.tunnel.address;
    std::string access = "    allow " + node.tunnel.peer + ";\n";
    for (const auto& address : node.additionalPeers) access += "    allow " + address + ";\n";
    return "worker_processes 1;\npid /tmp/nginx.pid;\nevents {}\nhttp {\n"
        "  access_log off;\n  port_in_redirect off;\n  client_max_body_size 100m;\n"
        "  server { listen " + ip + ":80; return 308 https://" + node.host + "$request_uri; }\n"
        "  server {\n    listen " + ip + ":8443 ssl;\n    server_name " + node.host + ";\n"
        "    ssl_certificate /tls/chain.pem;\n    ssl_certificate_key /tls/key.pem;\n"
        "    ssl_protocols TLSv1.2 TLSv1.3;\n" + access + "    deny all;\n"
        "    location / {\n      proxy_pass http://127.0.0.1:8080;\n      proxy_http_version 1.1;\n"
        "      proxy_set_header Host " + node.host + ";\n      proxy_set_header X-Forwarded-Proto https;\n"
        "      proxy_set_header Forwarded \"\";\n      proxy_set_header X-Forwarded-For $remote_addr;\n"
        "      proxy_set_header X-Real-IP $remote_addr;\n      proxy_buffering off;\n    }\n  }\n}\n";
}

Json Manifest(const Node& node, const fs::path& dir, const KeyForge::CertificateFiles& tls) {
    const auto udp = std::to_string(node.tunnel.port);
    Json ports = Json::array({node.bind + ":" + udp + ":" + udp + "/udp"});
    for (const auto port : MailPorts) {
        const auto number = std::to_string(port);
        ports.push_back(node.bind + ":" + number + ":" + number + "/tcp");
    }
    Json tunnel{
        {"image", "infrastructureboot/wireguard:local"}, {"pull_policy", "never"},
        {"entrypoint", {"/bin/sh", "/run/tunnel", "mail"}}, {"restart", "unless-stopped"},
        {"cap_drop", {"ALL"}}, {"cap_add", {"NET_ADMIN", "DAC_READ_SEARCH"}}, {"read_only", true},
        {"security_opt", {"no-new-privileges:true"}}, {"tmpfs", {"/run/wg:mode=0700"}},
        {"sysctls", {{"net.ipv4.ip_forward", "0"}, {"net.ipv6.conf.all.forwarding", "0"}}},
        {"ports", ports}, {"volumes", {node.tunnel.directory + ":/etc/wireguard:ro", (dir / "tunnel").string() + ":/run/tunnel:ro"}},
        {"healthcheck", {{"test", {"CMD-SHELL", "wg show wg0 >/dev/null && nft list table inet celestia_mail >/dev/null"}},
                         {"interval", "3s"}, {"timeout", "2s"}, {"retries", 5}}}
    };
    if (node.registry == "native") {
        const auto db = Json::parse(Private::Read(dir / "credential").substr(9));
        tunnel["extra_hosts"] = Json::array({db.at("host").get<std::string>() + "=10.76.10.1"});
    }
    const Json guarded{
        {"network_mode", "service:wireguard"}, {"restart", "unless-stopped"},
        {"depends_on", {{"wireguard", {{"condition", "service_healthy"}, {"restart", true}}}}}
    };
    Json mail = guarded;
    mail["image"] = "stalwartlabs/stalwart:v1.4.0";
    mail["user"] = "0:0";
    mail["entrypoint"] = {"/bin/sh", "/run/start-mail"};
    mail["volumes"] = {"config:/etc/stalwart", "data:/var/lib/stalwart",
        (dir / "start-mail").string() + ":/run/start-mail:ro", (dir / "credential").string() + ":/run/keyforge/.env:ro"};
    mail["healthcheck"] = {{"test", {"CMD-SHELL", "curl --noproxy '*' -fsS -o /dev/null http://127.0.0.1:8080/healthz/live && curl --noproxy '*' -fsS -o /dev/null http://127.0.0.1:8080/admin/"}},
        {"interval", "10s"}, {"timeout", "5s"}, {"start_period", "90s"}, {"retries", 3}};
    if (node.mailTls == "public") {
        const auto files = Provider<KeyForge::ICertificateProvider>("keyforge").EnsureCertificate("public", node.host);
        mail["volumes"].push_back(files.chain + ":/run/keyforge/public-chain.pem:ro");
        mail["volumes"].push_back(files.key + ":/run/keyforge/public-key.pem:ro");
        mail["tmpfs"] = {"/run/mail-tls:mode=0755,noexec,nosuid,nodev"};
    }
    mail["environment"] = {{"STALWART_HOSTNAME", node.host}, {"STALWART_PUBLIC_URL", "https://" + node.host},
        {"STALWART_RECOVERY_MODE_BIND", "127.0.0.1"}, {"STALWART_RECOVERY_MODE_PORT", "8080"}};
    if (!node.role.empty()) mail["environment"]["STALWART_ROLE"] = node.role;
    if (!node.shard.empty()) mail["environment"]["STALWART_PUSH_SHARD"] = node.shard;
    Json proxy = guarded;
    proxy["depends_on"]["mail"] = {{"condition", "service_healthy"}, {"restart", true}};
    proxy["image"] = "nginx:1.30-alpine";
    proxy["entrypoint"] = {"nginx", "-g", "daemon off;"};
    proxy["read_only"] = true;
    proxy["tmpfs"] = {"/tmp", "/var/cache/nginx"};
    proxy["volumes"] = {(dir / "nginx.conf").string() + ":/etc/nginx/nginx.conf:ro",
        tls.chain + ":/tls/chain.pem:ro", tls.key + ":/tls/key.pem:ro"};
    Json manifest{{"services", {{"wireguard", tunnel}, {"mail", mail}, {"panel", proxy}}},
                  {"volumes", {{"config", Json::object()}, {"data", Json::object()}}}};
    if (!node.databaseNetwork.empty()) {
        manifest["networks"] = {{"default", Json::object()},
            {"registry", {{"external", true}, {"name", node.databaseNetwork}}}};
        manifest["services"]["wireguard"]["networks"] = {"default", "registry"};
    }
    return manifest;
}

// The tunnel has its own network namespace. A running container alone
// cannot establish whether the configured operator peer is connected.
std::string PeerStatus(const fs::path& directory, const std::string& project) {
    auto args = Networking::ComposeArguments(directory, project);
    args.insert(args.end(), {"exec", "-T", "wireguard", "/bin/sh", "/run/tunnel", "status"});
    Core::LocalProcess::Options options;
    options.timeout = std::chrono::seconds(10);
    options.workingDirectory = directory.string();
    const auto result = Core::LocalProcess::Run(Networking::Tool("docker"), args, options);
    if (!result.exitCode && result.output == "healthy\n") return "healthy";
    if (result.exitCode == 1 && result.output == "degraded\n") return "degraded";
    return "unavailable";
}

Json Command(const std::string& flag, const std::string& profile, const CanvasCore::LocalAccess& local = {}) {
    const auto root = Private::Root("CELESTIA_RUNTIME_ROOT");
    const auto mail = Private::Require(root / "stalwart", true);
#ifdef __linux__
    if (flag == "stalwart-admin" || flag == "stalwart-edit") {
        return Stalwart::Manage(flag, profile, Asset(ExtensionId, "Schemas/mail-management.schema.json"),
            [&](const std::string& reference) {
                const auto folder = Private::Require(mail / ".management", true);
                const Private::Lock lock(folder);
                const auto line = Materialize(folder, "VALUE", "keyforge://stalwart/" + reference);
                return line.substr(6, line.size() - 7);
            }, local);
    }
#endif
    const auto inventory = Setting("STALWART_INVENTORY").empty() ? mail : Private::Root("STALWART_INVENTORY");
    if (flag == "stalwart-list") {
        const auto path = inventory / "nodes.json";
        return {{"nodes", fs::exists(path) ? Json::parse(Private::Read(path)) : Json::object()}};
    }
    Identifier(profile);
    if (flag == "stalwart-registry-down") {
        const auto group = Private::Require(Private::Require(root / "stalwart-registry") / profile);
        const Private::Lock lock(group);
        // An interrupted bootstrap can leave the private services running
        // before the success marker exists. They must still be stoppable.
        const auto network = "celestia-postgres-mail-" + profile + "_private";
        if (fs::exists(group / "initialized") && Private::Read(group / "initialized") != network)
            throw std::runtime_error("Managed mail registry identity mismatch.");
        const auto clients = Core::LocalProcess::Run(Networking::Tool("docker"),
            {"network", "inspect", network, "--format", "{{range .Containers}}{{println .Name}}{{end}}"});
        if (clients.exitCode) throw std::runtime_error("Managed network unavailable.");
        std::istringstream names(clients.output);
        for (std::string member; names >> member;) {
            if (member != CoordinatorProject(profile) + "-coordinator-1" &&
                member != "celestia-postgres-mail-" + profile + "-database-1")
                throw std::runtime_error("Stop all attached workloads before shutting down a managed registry.");
        }
        if (fs::exists(group / "compose.json"))
            Networking::Compose(group, CoordinatorProject(profile), "down");
        Provider<PostgreSQL::IPostgreSQLProvider>("postgresqlorchestrator").StopPostgreSQL("mail-" + profile);
        return {{"status", "stopped"}, {"cluster", profile}};
    }
    const auto project = "celestia-mail-" + profile;
    if (flag == "stalwart-down" || flag == "stalwart-status") {
        const auto directory = Private::Require(mail / profile);
        const Private::Lock lock(directory);
        if (flag == "stalwart-down") return Networking::Compose(directory, project, "down");
        auto result = Networking::Compose(directory, project, "status");
        result["node"] = Json::parse(Private::Read(directory / "node.json"));
        result["handshake"] = PeerStatus(directory, project);
        return result;
    }
    const bool commit = flag != "stalwart-plan";
    Node node(profile);
    auto& vpn = Provider<WireGuard::ITunnelProvider>("wireguardorchestrator");
    node.tunnel = vpn.TunnelFor("mail-" + profile, false);
    if (const auto* peers = dynamic_cast<const WireGuard::IAdditionalPeers*>(&vpn))
        node.additionalPeers = peers->AdditionalPeerAddresses();
    else if (!Setting("WIREGUARD_ADDITIONAL_PEERS").empty())
        throw std::runtime_error("Additional devices require an updated WireGuard extension.");
    Allocate(inventory, mail, node, commit, flag == "stalwart-registry-up");
    if (!commit) return node.Describe();

    const auto directory = Private::Require(mail / profile, true);
    const Private::Lock lock(directory);
    const auto state = directory / "node.json";
    if (fs::exists(state)) {
        const auto saved = Json::parse(Private::Read(state));
        if (saved.at("hostname") != node.host || saved.at("cluster") != node.cluster)
            throw std::runtime_error("Saved node identity does not match the inventory.");
    }
    node.tunnel = vpn.TunnelFor("mail-" + profile, true);
    const auto tls = Provider<KeyForge::ICertificateProvider>("keyforge").EnsureCertificate("internal", node.host);
    if (node.registry == "managed") ManagedRegistry(node, directory, root, flag != "stalwart-prepare");
    else if (node.registry == "native") {
        if (flag == "stalwart-up" || flag == "stalwart-registry-up") Networking::RequireDatabaseTunnel(true);
        NativeRegistry(node, directory, root, flag == "stalwart-registry-up");
    }
    else Deliver(node, directory);
    Private::Write(directory / "nginx.conf", Proxy(node));
    Private::Write(directory / "tunnel", Asset("wireguardorchestrator", "InfrastructureBoot/tunnel"));
    Private::Write(directory / "start-mail", Asset(ExtensionId, "start-mail"));
    Private::Write(directory / "compose.json", Manifest(node, directory, tls).dump(2));
    Private::Write(state, node.Describe().dump(2));
    auto receipt = node.Describe();
    receipt["status"] = "prepared";
    if (flag == "stalwart-registry-up") receipt["status"] = "registry-ready";
    if (flag == "stalwart-up") receipt["deployment"] = Networking::Compose(directory, project, "up");
    return receipt;
}
#endif
} // namespace

#ifdef __linux__
std::vector<std::string> StalwartOrchestratorModule::LocalEditTargets() const {
    const auto mail = Private::Require(Private::Root("CELESTIA_RUNTIME_ROOT") / "stalwart");
    const auto inventory = Setting("STALWART_INVENTORY").empty() ? mail : Private::Root("STALWART_INVENTORY");
    if (!fs::exists(inventory / "nodes.json")) return {};
    const auto nodes = Json::parse(Private::Read(inventory / "nodes.json"));
    if (!nodes.is_object() || nodes.size() > 4096) throw std::runtime_error("Invalid mail inventory.");
    std::vector<std::string> profiles;
    for (const auto& entry : nodes.items()) {
        Identifier(entry.key());
        const auto directory = mail / entry.key();
        if (!fs::exists(directory)) continue;
        const auto file = Private::Require(directory) / "node.json";
        if (fs::exists(file) && Json::parse(Private::Read(file)).at("profile") == entry.key())
            profiles.push_back(entry.key());
    }
    return profiles;
}

CanvasCore::LocalEditResult StalwartOrchestratorModule::EditLocal(
        const std::string& target, const CanvasCore::LocalAccess& local) {
    using CanvasCore::EditOutcome;
    if (!local()) return {EditOutcome::Cancelled, {}};
    Identifier(target);
    const auto profiles = LocalEditTargets();
    if (std::find(profiles.begin(), profiles.end(), target) == profiles.end())
        return {EditOutcome::Failed, "This mail profile is no longer available on this host."};
    const auto result = Command("stalwart-edit", target, local);
    const auto status = result.value("status", "");
    if (status == "cancelled") return {EditOutcome::Cancelled, {}};
    if (status == "unchanged") return {EditOutcome::Unchanged, {}};
    if (status == "listed") {
        const auto& items = result.at("items");
        CanvasCore::LocalEditResult reply{EditOutcome::Completed, std::to_string(items.size()) + " results on this page."};
        for (const auto& item : items) {
            auto detail = item.contains("id") ? "ID " + item.at("id").get<std::string>() : "Alias";
            if (item.contains("enable")) detail += item.at("enable").get<bool>() ? " · enabled" : " · disabled";
            reply.entries.emplace_back(item.at("name").get<std::string>(), detail);
        }
        return reply;
    }
    return {EditOutcome::Completed, "Mail request completed."};
}
#endif

std::vector<Core::FExtensionCliArgDescriptor> StalwartOrchestratorModule::GetCliArgDescriptors() const {
    return {
#ifndef _WIN32
            {"stalwart-setup", "Prepare a native mail cluster setup context.", true},
            {"configuration-depth", "Setup depth (auto, minimal, normal, advanced).", true},
#endif
            {"stalwart-plan", "Preview a mail profile and its VPN-only panel.", true},
            {"stalwart-prepare", "Reserve a hostname and prepare a managed mail deployment.", true},
            {"stalwart-registry-down", "Stop a detached cluster by ID and retain its PostgreSQL volume.", true},
            {"stalwart-registry-up", "Initialize the native registry once or start the managed database group and prepare a member.", true},
            {"stalwart-up", "Prepare and start a Stalwart profile.", true},
            {"stalwart-down", "Stop a profile, retaining data and identity.", true},
            {"stalwart-status", "Read profile, service health and WireGuard handshake state.", true},
#ifdef __linux__
            {"stalwart-admin", "Manage domains, mailboxes, aliases and login locks via a protected JSON request.", true},
            {"stalwart-edit", "Open the schema-driven private administration form for a mail profile.", true},
#endif
            {"stalwart-list", "Read the assigned mail server inventory.", false}};
}

void StalwartOrchestratorModule::ApplyCliArgs(const std::vector<Core::FExtensionCliArg>& args) {
    try {
#ifndef _WIN32
        const Core::FExtensionCliArg* action = nullptr;
        const Core::FExtensionCliArg* depth = nullptr;
        for (const auto& arg : args) {
            auto& target = arg.Flag == "configuration-depth" ? depth : action;
            if (target) throw std::invalid_argument("Supply one mail action and at most one configuration depth.");
            target = &arg;
        }
        if (!action) return;
        const bool setup = action->Flag == "stalwart-setup";
        if (depth && !setup) throw std::invalid_argument("Configuration depth applies to setup.");
        const auto result = setup ? SetupMail(action->Value, depth ? depth->Value : "auto") :
                                    Command(action->Flag, action->Value);
        std::cout << result.dump() + '\n' << std::flush;
#else
        throw std::runtime_error("Stalwart hosting requires Linux.");
#endif
        Core::ProgressTracker::Publish({"stalwart", ExtensionId, "Stalwart action completed.", 100, false, false});
    } catch (const std::exception& error) {
        std::cout << Json{{"status", "failed"}, {"error", error.what()}}.dump() + '\n' << std::flush;
        Core::ProgressTracker::Publish({"stalwart", ExtensionId, "Stalwart action failed.", 100, false, true});
    }
}

Core::NovaCapabilityDescriptor StalwartOrchestratorModule::GetCapabilityDescriptor() const {
    Core::NovaCapabilityDescriptor descriptor;
    descriptor.providerId = ExtensionId;
    descriptor.displayName = "Stalwart";
    descriptor.description = "Mail hosting with WireGuard-only administration.";
    descriptor.serviceCapabilities = {"stalwart.plan", "stalwart.prepare", "stalwart.up", "stalwart.down", "stalwart.status", "stalwart.list", "stalwart.registry"};
#ifdef __linux__
    descriptor.serviceCapabilities.insert(descriptor.serviceCapabilities.end(), {"stalwart.admin", "stalwart.edit", "stalwart.setup", "stalwart.native"});
#endif
    return descriptor;
}

Core::NovaHealthSnapshot StalwartOrchestratorModule::GetHealthSnapshot() const {
    return {"unknown", "Use --stalwart-status with the deployed profile.", {}};
}

NOVA_DECLARE_MODULE_FACTORY(NOVA_EXPORT, StalwartOrchestratorModule)
