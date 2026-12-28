#include "DnsSync.h"

#ifndef _WIN32
#include "../../Compose.h"
#include "ExtensionSpecific/PublicApiCatalog.h"

#include <arpa/inet.h>
#include <set>

namespace NovaCoreDNS {
namespace {
namespace Files = Core::PrivateDirectory;
namespace Catalog = Core::PublicApiCatalog;
constexpr auto ResolverImage = "celestia/private-dns:1.15.0-mdns-recursor-1.6.0-v2";

void Check(bool valid) {
    if (!valid) throw std::invalid_argument("Invalid private resolver profile or DNS inventory.");
}

Json Document(const Path& path) {
    auto value = Json::parse(Files::Read(path, 262144), [](int depth, Json::parse_event_t, Json&) {
        Check(depth <= 8);
        return true;
    });
    Check(value.is_object() && value.at("schema_version").is_number_integer() && value.at("schema_version") == 1);
    return value;
}

unsigned Address(const std::string& ip) {
    in_addr value{};
    Check(ip.find('\0') == std::string::npos && inet_pton(AF_INET, ip.c_str(), &value) == 1);
    const auto host = ntohl(value.s_addr);
    Check((host >> 24) == 10 || (host >> 20) == 0xac1 || (host >> 16) == 0xc0a8 || host == 0x7f000001);
    return host;
}

std::string Port(const Json& value) {
    Check(value.is_number_unsigned() && value >= 1 && value <= 65535);
    return value.dump();
}

std::string Access(const Json& clients) {
    Check(clients.is_array() && !clients.empty() && clients.size() <= 16);
    std::string result = "    acl {\n";
    for (const auto& client : clients) {
        const auto cidr = client.get<std::string>();
        const auto slash = cidr.find('/');
        Check(slash != std::string::npos && cidr.size() <= slash + 3);
        const auto ip = Address(cidr.substr(0, slash));
        const auto bits = cidr.substr(slash + 1);
        Check(!bits.empty() && bits.find_first_not_of("0123456789") == std::string::npos);
        const auto length = std::stoi(bits);
        const int minimum = (ip >> 24) == 10 ? 8 : (ip >> 20) == 0xac1 ? 12 : (ip >> 16) == 0xc0a8 ? 16 : 32;
        Check(length >= minimum && length <= 32 && std::to_string(length) == bits);
        const auto hostMask = (1u << (32 - length)) - 1u;
        Check((ip & hostMask) == 0);
        result += "        allow net " + cidr + "\n";
    }
    return result + "        block net *\n    }\n";
}

Json Service(const std::string& image, const Path& file, const std::string& target) {
    return {{"image", image}, {"pull_policy", "never"}, {"network_mode", "host"}, {"restart", "unless-stopped"},
            {"read_only", true}, {"cap_drop", {"ALL"}}, {"security_opt", {"no-new-privileges:true"}},
            {"user", std::to_string(geteuid()) + ":" + std::to_string(getegid())},
            {"volumes", {file.string() + ":" + target + ":ro"}}};
}
} // namespace

Json Resolver(const std::string& action, const Path& profile) {
    const auto root = Files::Root("CELESTIA_DNS_PRIVATE_ROOT");
    const Files::Lock lock(root);
    if (const auto* served = std::getenv("CELESTIA_COREDNS_RUNTIME_ROOT"); served && *served)
        Check(root != Path(served).lexically_normal());
    Check(!std::filesystem::exists(root / "revisions") && !std::filesystem::exists(root / "cluster.json"));
    if (!std::filesystem::exists(root / "port"))
        Check(!std::filesystem::exists(root / "Corefile") && !std::filesystem::exists(root / "compose.json"));
    if (action != "prepare") {
        Check(action == "up" || action == "down" || action == "status");
        const auto port = Port(Json::parse(Files::Read(root / "port", 16)));
        return Networking::Compose(root, "celestia-private-dns-" + port, action);
    }
    const auto cfg = Document(profile);
    Check(cfg.size() == 7 + cfg.count("mdns") + cfg.count("commands") + cfg.count("panels"));
    const auto bind = cfg.at("bind").get<std::string>();
    Address(bind);
    const auto port = Port(cfg.at("port"));
    const auto backend = Port(cfg.at("unboundPort"));
    Check(cfg.at("port") >= 1024 && cfg.at("unboundPort") >= 1024 && port != backend);
    const auto& primary = cfg.at("authoritative");
    const auto address = primary.at("address").get<std::string>();
    Address(address);
    const auto authPort = Port(primary.at("port"));
    Check(primary.size() == 2 && (address != bind || authPort != port) &&
          (address != "127.0.0.1" || authPort != backend));
    const auto options = ":" + port + " {\n    bind " + bind + "\n    errors\n" + Access(cfg.at("clients"));
    std::string corefile = "epicnova.net" + options + "    forward . " + address + ":" + authPort + "\n}\n";
    // Serve approved VPN addresses in private, more-specific zones. Neither
    // publishing the public apex nor flushing the Redis cache can expose them.
    std::set<std::string> overrides;
    const auto addPrivate = [&](const std::string& name, const std::string& ip) {
        Address(ip);
        Check(overrides.insert(name).second);
        corefile += name + options + "    hosts /dev/null {\n        " + ip + " " + name +
            "\n        ttl 30\n        no_reverse\n        reload 0\n    }\n}\n";
    };
    if (cfg.contains("commands")) {
        const auto& commands = cfg.at("commands");
        Check(commands.is_array() && commands.size() <= 128);
        for (const auto& entry : commands) {
            const auto& service = Catalog::Identifier(entry.at("service"));
            const auto& host = Catalog::Identifier(entry.at("host_id"));
            Check(entry.size() == 3 && Catalog::IsDnsLabel(host) && host.rfind("cmd-", 0) != 0 &&
                  Catalog::IsOneOf(service, {"auth-api", "celestia-primary", "novacdnservice", "novagatewayservice"}));
            addPrivate(Catalog::DeploymentHostname(service, "development", "cmd-" + host, "testing"),
                       entry.at("address").get<std::string>());
        }
    }
    if (cfg.contains("panels")) {
        const auto& panels = cfg.at("panels");
        Check(panels.is_array() && panels.size() <= 128);
        for (const auto& panel : panels) {
            const auto& node = panel.at("node");
            Check(panel.size() == 2 && node.is_number_unsigned() && node >= 1 && node <= 65535);
            addPrivate("mlsrv" + node.dump() + ".epicnova.net", panel.at("address").get<std::string>());
        }
    }
    const auto& sites = cfg.at("sites");
    Check(sites.is_array() && sites.size() <= 16);
    std::set<std::string> names;
    for (const auto& site : sites) {
        const auto name = site.at("name").get<std::string>();
        const auto resolver = site.at("address").get<std::string>();
        Address(resolver);
        const auto upstream = Port(site.at("port"));
        Check(site.size() == 3 && Catalog::IsDnsLabel(name) && name != "mdns" && names.insert(name).second &&
              (resolver != bind || upstream != port) && (resolver != "127.0.0.1" || upstream != backend));
        corefile += name + ".home.arpa" + options +
            "    recursor {\n        client_ip_metrics false\n        resolver site {\n            urls udp://" +
            resolver + ":" + upstream + "\n            timeout_ms 500\n        }\n        alias * {\n"
            "            resolver_name site\n            ttl 30\n        }\n    }\n}\n";
    }
    if (cfg.contains("mdns")) {
        const auto& discovery = cfg.at("mdns");
        const auto interface = discovery.at("interfaceAddress").get<std::string>();
        Address(interface);
        const auto filter = discovery.at("filter").get<std::string>();
        Check(discovery.size() == 2 && Catalog::IsDnsLabel(filter));
        corefile += "mdns.home.arpa" + options + "    mdns mdns.home.arpa 1 " + filter + " " + interface + "\n}\n";
    }
    corefile += "." + options + "    forward . 127.0.0.1:" + backend + "\n}\n";
    const std::string unbound = "server:\n    interface: 127.0.0.1\n    port: " + backend +
        "\n    access-control: 127.0.0.1/32 allow\n    access-control: 0.0.0.0/0 refuse\n"
        "    username: \"\"\n    chroot: \"\"\n    pidfile: \"\"\n    use-syslog: no\n    do-ip6: no\n"
        "    hide-identity: yes\n    hide-version: yes\n    qname-minimisation: yes\n"
        "    trust-anchor-file: \"/usr/share/dns/root.key\"\n"
        "    local-zone: \"local.\" refuse\n    local-zone: \"epicnova.net.\" refuse\n"
        "    local-zone: \"home.arpa.\" refuse\n";
    if (std::filesystem::exists(root / "port")) Check(Files::Read(root / "port", 16) == port);
    Files::Write(root / "port", port);
    Files::Write(root / "Corefile", corefile);
    Files::Write(root / "private.conf", unbound);
    auto resolver = Service(ResolverImage, root / "Corefile", "/Corefile");
    resolver["depends_on"] = {"unbound"};
    const Json services{{"resolver", resolver}, {"unbound", Service("celestia/unbound:trixie",
        root / "private.conf", "/etc/unbound/private.conf")}};
    Files::Write(root / "compose.json", Json{{"services", services}}.dump(2));
    return {{"status", "prepared"}, {"bind", bind}, {"port", cfg.at("port")},
            {"mdns", cfg.contains("mdns")}, {"sites", sites.size()}};
}

// Produce a reviewable change. Only the existing primary publish/apply paths
// can activate it. Never place private interfaces or command targets in DNS.
Json InventoryPlan(const Path& root, const Path& inventory) {
    if (std::filesystem::exists(root / "cluster.json") &&
        Json::parse(Files::Read(root / "cluster.json")).at("role") != "primary")
        throw std::runtime_error("Run inventory planning on the primary.");
    auto current = Show(root, "active");
    auto& spec = current.at("specification");
    const auto data = Document(inventory);
    const auto& instances = data.at("instances");
    Check(instances.is_array() && instances.size() <= 128);
    auto& zones = spec.at("zones");
    auto zone = std::find_if(zones.begin(), zones.end(), [](const auto& entry) {
        return entry.at("name") == "epicnova.net";
    });
    Check(zone != zones.end());
    auto& records = zone->at("records");
    std::set<std::string> names;
    std::size_t added = 0;
    for (const auto& item : instances) {
        const auto host = item.at("host_id").get<std::string>();
        Check(host.rfind("cmd-", 0) != 0 && Catalog::IsDnsLabel(Catalog::Identifier(item.at("id"))));
        const auto fqdn = Catalog::DeploymentHostname(Catalog::Identifier(item.at("service")),
            Catalog::Identifier(item.at("environment")), host, Catalog::Identifier(item.at("deployment")));
        Check(item.at("hostname") == fqdn && names.insert(fqdn).second);
        const auto owner = fqdn.substr(0, fqdn.size() - std::string_view(".epicnova.net").size());
        bool exists = false;
        for (const auto& record : records) {
            if (record.at("name") != owner) continue;
            Check(record.at("type") == "CNAME" && record.at("value") == "gateway-ingress.api.epicnova.net");
            exists = true;
        }
        if (!exists) {
            records.push_back({{"name", owner}, {"type", "CNAME"}, {"value", "gateway-ingress.api.epicnova.net"}, {"ttl", 60}});
            ++added;
        }
    }
    ParsePlan(spec.dump());
    current["added"] = added;
    return current;
}
} // namespace NovaCoreDNS
#endif
