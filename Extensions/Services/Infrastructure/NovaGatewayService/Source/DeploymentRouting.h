#pragma once

#include "ExtensionSpecific/PublicApiCatalog.h"

#include <array>
#include <cstdint>
#include <optional>
#include <set>
#include <map>
#include <regex>

namespace Gateway::DeploymentRouting {

namespace Catalog = Core::PublicApiCatalog;

enum class Surface { Gateway, Primary, Auth, Cdn };

struct Service {
    std::string_view id;
    Surface surface;
    std::string_view probe;
    std::string_view composeOrigin;
};

inline constexpr std::array Services{
    Service{"novagatewayservice", Surface::Gateway, "gateway", "http://gateway-runtime:8090"},
    Service{"celestia-primary", Surface::Primary, "primary", "http://celestia-primary:19080"},
    Service{"auth-api", Surface::Auth, "auth", "http://auth-api:8080"},
    Service{"novacdnservice", Surface::Cdn, "cdn", "http://cdn:8091"},
};

inline const Service& FindService(std::string_view id) {
    const auto match = std::find_if(Services.begin(), Services.end(), [id](const auto& service) {
        return service.id == id;
    });
    if (match == Services.end()) throw Catalog::InvalidCatalog();
    return *match;
}

struct Instance {
    std::string id;
    Service service;
    std::string upstream;
};

struct SharedRoute {
    Surface surface;
    bool inScope;
    std::size_t index;
};

struct CommandRoute {
    Instance instance;
    std::string hostname;
};

struct Registry {
    std::map<std::string, CommandRoute, std::less<>> commands;
    std::map<std::string, Instance, std::less<>> instances;
    std::map<std::string, SharedRoute, std::less<>> sharedRoutes;
};

inline constexpr std::string_view Https = "https://";
inline constexpr std::size_t MaximumInstances = 128;

inline bool IsBranchAuthority(std::string_view authority) {
    authority = authority.substr(0, authority.find(':'));
    if (!authority.empty() && authority.back() == '.') authority.remove_suffix(1);
    constexpr std::string_view suffix = ".epicnova.net";
    if (authority.size() <= suffix.size() || authority.substr(authority.size() - suffix.size()) != suffix) return false;
    const auto instance = authority.find('.');
    if (instance == std::string_view::npos) return false;
    authority.remove_prefix(instance + 1);
    if (authority.size() <= suffix.size()) return false;
    const auto branch = authority.substr(0, authority.find('.'));
    const auto tail = authority.substr(0, authority.size() - suffix.size());
    const auto delimiter = tail.rfind('.');
    const auto deployment = delimiter == std::string_view::npos ? tail : tail.substr(delimiter + 1);
    // Reserve both the current format and obsolete branch names to prevent
    // malformed or stale hosts falling through to unrestricted routes.
    return Catalog::IsOneOf(deployment, {"hikarukuns-path", "satoshis-venture", "akitos-genesis", "satorus-laboratory"}) ||
           Catalog::IsOneOf(branch,
                            {"yukichans-empire", "akiras-harbor", "sakuras-playtime",
                             "hikarukuns-path", "satoshis-venture", "akitos-genesis", "satorus-laboratory"});
}

inline std::string NormalizeAuthority(std::string authority) {
    for (auto& character : authority) {
        if (character >= 'A' && character <= 'Z') character = static_cast<char>(character + ('a' - 'A'));
    }
    return authority;
}

inline std::string_view Hostname(std::string_view authority) {
    authority = authority.substr(0, authority.find(':'));
    if (!authority.empty() && authority.back() == '.') authority.remove_suffix(1);
    return authority;
}

inline bool IsCanonicalHostname(std::string_view hostname) {
    if (hostname.empty() || hostname.size() > 253 || hostname.back() == '.' ||
        hostname.find('.') == std::string_view::npos) return false;
    const auto lastLabel = hostname.substr(hostname.rfind('.') + 1);
    if (std::none_of(lastLabel.begin(), lastLabel.end(), [](char c) { return c >= 'a' && c <= 'z'; })) {
        return false;
    }
    for (;;) {
        const auto dot = hostname.find('.');
        const auto label = hostname.substr(0, dot);
        if (label.empty() || label.size() > 63 || label.front() == '-' || label.back() == '-' ||
            std::any_of(label.begin(), label.end(), [](char c) {
                return !(c >= 'a' && c <= 'z') && !(c >= '0' && c <= '9') && c != '-';
            })) return false;
        if (dot == std::string_view::npos) return true;
        hostname.remove_prefix(dot + 1);
    }
}

inline Registry Load(const std::string& path, std::string_view environment,
                     std::string_view deployment, bool allowComposeHttp) {
    if (path.empty()) return {};
    const auto document = Catalog::ReadDescriptor(std::filesystem::u8path(path));
    if (document.is_null() || !document.at("schema_version").is_number_integer() ||
        document.at("schema_version") != 1 || !document.at("instances").is_array() ||
        document.at("instances").size() > MaximumInstances) throw Catalog::InvalidCatalog();

    Registry result;
    std::set<Surface> sharedSurfaces;
    // Command targets are derived exclusively from an administrator-owned
    // inventory. They are never gateway upstreams or load-balancer candidates.
    if (const auto commands = document.find("local_commands"); commands != document.end()) {
        if (!commands->is_array() || commands->size() > MaximumInstances) throw Catalog::InvalidCatalog();
        for (const auto& entry : *commands) {
            if (!entry.is_object() || entry.size() != 4) throw Catalog::InvalidCatalog();
            const auto& id = Catalog::Identifier(entry.at("id"));
            const auto& service = FindService(Catalog::Identifier(entry.at("service")));
            const auto& host = Catalog::Identifier(entry.at("host_id"));
            const auto& target = Catalog::Identifier(entry.at("command_host_id"));
            if (!Catalog::IsDnsLabel(id) || host.rfind("cmd-", 0) == 0 ||
                target != "cmd-" + host) throw Catalog::InvalidCatalog();
            const auto name = Catalog::DeploymentHostname(service.id, "development", host, "testing");
            const auto command = Catalog::DeploymentHostname(service.id, "development", target, "testing");
            if (!result.commands.emplace(name, CommandRoute{{id, service, {}}, command}).second)
                throw Catalog::InvalidCatalog();
        }
    }
    if (const auto routes = document.find("shared_routes"); routes != document.end()) {
        if (!routes->is_array() || routes->size() > MaximumInstances) throw Catalog::InvalidCatalog();
        for (const auto& route : *routes) {
            const auto& hostname = Catalog::Text(route.at("hostname"), 253);
            const auto& routeEnvironment = Catalog::Text(route.at("environment"), 16);
            const auto& routeDeployment = Catalog::Text(route.at("deployment"), 16);
            const auto& service = FindService(Catalog::Identifier(route.at("service")));
            const bool inScope = routeEnvironment == environment && routeDeployment == deployment;
            if (!IsCanonicalHostname(hostname) || IsBranchAuthority(hostname) ||
                !Catalog::IsEnvironment(routeEnvironment) || !Catalog::IsDeployment(routeDeployment) ||
                !result.sharedRoutes.emplace(hostname, SharedRoute{service.surface, inScope, result.sharedRoutes.size()}).second) {
                throw Catalog::InvalidCatalog();
            }
            if (inScope) sharedSurfaces.insert(service.surface);
        }
    }

    std::set<std::pair<Surface, std::string>> sharedInstanceIds;
    static const std::regex httpsEndpoint(R"(^https://(?:[A-Za-z0-9][A-Za-z0-9.-]*|\[[0-9A-Fa-f:]+\])(?::[0-9]{1,5})?$)");
    for (const auto& entry : document.at("instances")) {
        if (!entry.contains("route")) continue;
        const auto& route = entry.at("route");
        const auto& routeEnvironment = Catalog::Text(route.at("environment"), 16);
        const auto& routeDeployment = Catalog::Text(route.at("deployment"), 16);
        const auto& publicOrigin = route.at("public_origin").get_ref<const std::string&>();
        const auto& id = Catalog::Identifier(entry.at("id"));
        const auto& serviceId = Catalog::Identifier(entry.at("service"));
        const auto& hostId = Catalog::Identifier(entry.at("host_id"));
        if (!Catalog::IsDnsLabel(id) || !Catalog::IsDeploymentOrigin(publicOrigin, serviceId, routeEnvironment, hostId, routeDeployment) ||
            result.commands.count(publicOrigin.substr(Https.size()))) throw Catalog::InvalidCatalog();
        if (routeEnvironment != environment || routeDeployment != deployment) continue;

        const auto& service = FindService(Catalog::Identifier(entry.at("service")));
        const auto& probe = Catalog::Identifier(entry.at("probe"));
        const auto& upstream = route.at("upstream").get_ref<const std::string&>();
        if (probe != service.probe || upstream.size() > 240 ||
            ((!allowComposeHttp || upstream != service.composeOrigin) && !std::regex_match(upstream, httpsEndpoint))) {
            throw Catalog::InvalidCatalog();
        }
        if (upstream.compare(0, Https.size(), Https) == 0) {
            const auto authority = NormalizeAuthority(upstream.substr(Https.size()));
            if (IsBranchAuthority(authority) || result.sharedRoutes.count(Hostname(authority)) != 0) {
                throw Catalog::InvalidCatalog();
            }
        }
        if (sharedSurfaces.count(service.surface) != 0 && !sharedInstanceIds.emplace(service.surface, id).second) {
            throw Catalog::InvalidCatalog();
        }
        if (!result.instances.emplace(publicOrigin.substr(Https.size()), Instance{id, service, upstream}).second) {
            throw Catalog::InvalidCatalog();
        }
    }
    return result;
}

struct Admission {
    std::uint32_t weight;
    std::uint64_t revision;
};

struct Eligibility {
    std::optional<std::pair<std::uint64_t, std::uint64_t>> version;
    std::uint64_t validUntil = 0;
    std::map<std::string, Admission, std::less<>> healthy;
};

inline std::uint64_t UnsignedField(const Catalog::Json& value) {
    if (!value.is_number_unsigned()) throw Catalog::InvalidCatalog();
    return value.get<std::uint64_t>();
}

inline Eligibility ReadEligibility(const Catalog::Json& document, const Registry& registry,
                                   std::string_view environment, std::string_view deployment) {
    const auto& instances = document.at("instances");
    if (!document.at("schema_version").is_number_integer() || document.at("schema_version") != 1 ||
        !document.at("environment").is_string() ||
        std::string_view(document.at("environment").get_ref<const std::string&>()) != environment ||
        !document.at("deployment").is_string() ||
        std::string_view(document.at("deployment").get_ref<const std::string&>()) != deployment ||
        !instances.is_array() || instances.size() > MaximumInstances) throw Catalog::InvalidCatalog();

    std::set<std::pair<std::string, std::string>> identities;
    Eligibility result;
    if (document.contains("term") || document.contains("revision") || document.contains("valid_until")) {
        result.version.emplace(UnsignedField(document.at("term")), UnsignedField(document.at("revision")));
        result.validUntil = UnsignedField(document.at("valid_until"));
    }
    for (const auto& entry : instances) {
        const auto& service = Catalog::Identifier(entry.at("service"));
        const auto& id = Catalog::Identifier(entry.at("id"));
        const auto& origin = entry.at("public_origin").get_ref<const std::string&>();
        if (!identities.emplace(service, id).second) throw Catalog::InvalidCatalog();
        if (!Catalog::IsDeploymentOrigin(origin, service, environment, Catalog::Identifier(entry.at("host_id")), deployment))
            continue;
        const auto authority = std::string_view(origin).substr(Https.size());
        const auto instance = registry.instances.find(authority);
        if (instance != registry.instances.end() && instance->second.id == id && instance->second.service.id == service) {
            Admission admission{100, 0};
            if (result.version || entry.contains("weight") || entry.contains("update_phase") ||
                entry.contains("instance_revision")) {
                const auto& phase = entry.at("update_phase");
                const auto weight = UnsignedField(entry.at("weight"));
                if (weight == 0 || weight > 100) throw Catalog::InvalidCatalog();
                admission = {static_cast<std::uint32_t>(weight), UnsignedField(entry.at("instance_revision"))};
                if (phase == "warming" || phase == "draining" || phase == "offline") continue;
                if (phase != "ready") throw Catalog::InvalidCatalog();
            }
            result.healthy.emplace(authority, admission);
        }
    }
    return result;
}

} // namespace Gateway::DeploymentRouting
