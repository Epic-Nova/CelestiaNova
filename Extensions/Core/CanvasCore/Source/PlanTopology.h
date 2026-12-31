#pragma once

#include "ServicePlan.h"
#include "Utils/TopologyModel.h"

#include <filesystem>
#include <map>
#include <set>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

namespace CanvasCore::Client {

namespace PlanTopology {
namespace fs = std::filesystem;
using OwnerPlan::Check;
using OwnerPlan::Json;
using Links = std::set<std::pair<std::string, std::string>>;

// CelestiaNova sets the working directory to the runtime root on startup.
// Neither the selected file nor its catalog URL may redirect asset lookups.
inline fs::path Assets() {
    return fs::current_path() / "Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot";
}

inline fs::path Example() {
    return Assets() / "examples/ubuntu22-owner.infraboot";
}

// Display order follows the four rings of the Gateway infrastructure planner.
// Only known service ids and static labels enter the UI. A plan's source and
// configuration are private, even if a field looks like a useful description.
struct Service {
    const char* id;
    const char* label;
    const char* layer;
    const char* description;
};
inline constexpr Service Services[] = {
    {"mariadb", "MariaDB", "Data", "Application databases"},
    {"postgresql", "PostgreSQL", "Data", "Network, mail and DNS databases"},
    {"redis", "Redis", "Data", "Shared cache and sessions"},
    {"keyforge", "KeyForge", "Data", "Keys and certificates"},
    {"wireguard", "WireGuard", "Control", "Private network access"},
    {"celestia", "Celestia Primary", "Control", "Service orchestration"},
    {"auth-api", "Auth API", "Control", "Identity and permissions"},
    {"provider-host", "Provider Host", "Control", "Authentication providers"},
    {"coredns", "CoreDNS", "Control", "Authoritative DNS"},
    {"rabbitmq", "RabbitMQ", "Services", "Message broker"},
    {"registry", "Package Registry", "Services", "Versioned packages"},
    {"fleet-registry", "Fleet Registry", "Services", "Host and release assignments"},
    {"package-service", "Package Service", "Services", "Update distribution"},
    {"stalwart", "Stalwart", "Services", "Mail server"},
    {"storage-api", "Storage API", "Services", "Application storage"},
    {"everything-gorgeous-api", "Everything Gorgeous API", "Services", "Application API"},
    {"portfolio-api", "Portfolio API", "Services", "Portfolio backend"},
    {"gateway", "Gateway", "Edge", "Request routing"},
    {"cdn", "CDN", "Edge", "Content delivery"},
    {"network-portal", "Network Portal", "Edge", "Network administration"},
    {"portal-tls", "Portal TLS", "Edge", "Private HTTPS access"},
    {"novaverse", "Novaverse", "Edge", "Website"},
    {"document-center", "Document Center", "Edge", "Documentation"},
    {"portfolio-web", "Portfolio", "Edge", "Portfolio frontend"},
    {"studio-web", "Studio", "Edge", "Studio website"},
};

inline std::string ReadPrivate(const std::string& path) {
    const auto file = OwnerPlan::Import::Path(path);
    Check(file.extension() == ".infraboot");
#ifdef _WIN32
    return OwnerPlan::Import::Read(file, true);
#else
    const OwnerPlan::Import::Descriptor dir(OwnerPlan::Import::Directory(file.parent_path()));
    OwnerPlan::Import::CheckWorkspace(dir.Get());
    return OwnerPlan::Import::Read(dir.Get(), file.filename().c_str(), true);
#endif
}

inline Json Parse(const std::string& bytes) {
    Check(!bytes.empty() && bytes.size() <= OwnerPlan::Limit && bytes.find('\0') == bytes.npos);
    std::vector<std::set<std::string>> keys;
    return Json::parse(bytes, [&](int depth, Json::parse_event_t event, Json& item) {
        Check(depth <= 16);
        if (event == Json::parse_event_t::object_start) keys.emplace_back();
        if (event == Json::parse_event_t::key) Check(keys.back().insert(item.get<std::string>()).second);
        if (event == Json::parse_event_t::object_end) keys.pop_back();
        return true;
    });
}

inline void CheckHost(const std::string& host) {
    Check(!host.empty() && host.size() <= 253 && host.back() != '.' &&
          host.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789-.") == host.npos);
    const bool numeric = host.find_first_not_of("0123456789.") == host.npos;
    int count = 0;
    for (std::size_t start = 0; start < host.size();) {
        const auto label = host.substr(start, host.find('.', start) - start);
        Check(!label.empty() && label.size() <= 63 && label.front() != '-' && label.back() != '-');
        if (numeric) Check(label.size() <= 3 && (label.size() == 1 || label.front() != '0') && std::stoi(label) <= 255);
        ++count;
        start += label.size() + 1;
    }
    Check(!numeric || count == 4);
}

inline Links Edges(const Json& plan) {
    const auto& edges = plan.at("edges");
    Check(edges.is_array() && edges.size() <= 1024);
    Links links;
    for (const auto& edge : edges) {
        Check(edge.is_object() && edge.size() == 2);
        const auto from = edge.at("from").get<std::string>();
        const auto to = edge.at("to").get<std::string>();
        Check(from != to && links.emplace(from, to).second);
    }
    return links;
}

using Placements = std::map<std::string, const Json*>;

// A draft may have incomplete settings or disabled services, but its fixed
// placements and dependency graph must still match the installed catalog.
inline void CheckOwner(const Json& plan, const Placements& nodes, const Links& links, const Json& example) {
    Check(plan.at("catalog") == example.at("catalog") && nodes.size() == example.at("nodes").size() &&
          links == Edges(example));
    for (const auto& expected : example.at("nodes")) {
        const auto& node = *nodes.at(expected.at("id").get<std::string>());
        Check(node.at("install") == expected.at("install") && node.at("target") == expected.at("target") &&
              node.contains("source") == expected.contains("source"));
    }
}

// Same offering selection as control.mjs developmentCatalog(). Full checks
// (catalog digest, credential and parameter values) stay with Validate / Apply.
inline void CheckLocal(const Placements& nodes, const Links& links) {
    const auto bindings = Parse(OwnerPlan::Import::ReadSource(Assets() / "deploy/infrastructure-bindings.json"));
    const auto& services = bindings.at("services");
    Check(bindings.at("schema_version") == 1 && services.is_object());
    Links required;
    std::size_t selected = 0;
    for (auto it = services.begin(); it != services.end(); ++it) {
        const auto& id = it.key();
        const bool mandatory = it->value("default", false) || id == "celestia";
        if (!mandatory && id != "cdn" && id != "storage-api") continue;
        const auto placement = nodes.find(id);
        if (placement == nodes.end()) {
            Check(!mandatory);
            continue;
        }
        ++selected;
        const auto& node = *placement->second;
        Check(node.size() == 3u + node.count("credential_ref") + node.count("configuration"));
        if (node.contains("credential_ref")) {
            const auto ref = node.at("credential_ref").get<std::string>();
            Check(ref.size() <= 1024 && ref.rfind("keyforge://", 0) == 0);
        }
        if (node.contains("configuration")) {
            const auto& config = node.at("configuration");
            Check(config.is_object() && config.size() == 3 && config.at("extension_id") == it->at("extension_id") &&
                  config.at("schema_version") == 1 && config.at("values").is_object());
        }
        for (const auto& dep : it->value("requires", std::vector<std::string>{})) {
            Check(nodes.count(dep));
            required.emplace(id, dep);
        }
    }
    Check(selected == nodes.size() && required == links);
}

inline ::Utils::Topology::Model Build(const std::string& bytes, bool preview) {
    const auto plan = Parse(bytes);
    Check(plan.is_object() && plan.size() == (plan.contains("owner_email") ? 5u : 4u) && plan.at("version").is_number_integer() && plan.at("version") == 2);
    const auto& catalog = plan.at("catalog");
    const auto pin = catalog.at("fingerprint").get<std::string>();
    Check(catalog.is_object() && catalog.size() == 2 && pin.size() == 64 &&
          pin.find_first_not_of("0123456789abcdef") == pin.npos);
    const bool owner = catalog.at("base_url") == "https://owner.invalid";
    Check(owner || !plan.contains("owner_email"));
    Check(owner || (!preview && catalog.at("base_url") == "https://localhost:8443"));

    Placements nodes;
    const auto& entries = plan.at("nodes");
    Check(entries.is_array() && !entries.empty() && entries.size() <= 128);
    for (const auto& node : entries) {
        Check(node.is_object() && (node.at("install") == "native" || node.at("install") == "container"));
        CheckHost(node.at("target").get<std::string>());
        Check(nodes.emplace(node.at("id").get<std::string>(), &node).second);
    }
    const auto links = Edges(plan);
    if (owner) {
        OwnerPlan::Draft::ValidateImport(bytes);
        if (!preview) CheckOwner(plan, nodes, links, Parse(OwnerPlan::Import::ReadSource(Example())));
    } else {
        CheckLocal(nodes, links);
    }

    ::Utils::Topology::Model model;
    model.title = preview ? "Ubuntu owner example" : owner ? "Ubuntu owner plan" : "Local development plan";
    model.subtitle = preview ? "Preview only" : "Draft settings · Validate before setup";
    for (const auto& service : Services) {
        const auto found = nodes.find(service.id);
        if (found == nodes.end()) continue;
        const auto& placement = *found->second;
        ::Utils::Topology::Node node;
        node.id = service.id;
        node.label = service.label;
        node.layer = service.layer;
        node.kind = placement.at("install") == "native" ? "Native" : "Container";
        node.host = placement.at("target").get<std::string>();
        node.detail = service.description;
        node.status = "Planned";
        if (placement.contains("source")) {
            const auto& source = placement.at("source");
            OwnerPlan::Service entry{node.id, 0, source.at("enabled").get<bool>(), {}};
            for (std::size_t i = 0; i < OwnerPlan::Fields.size(); ++i)
                entry.values[i] = source.at(OwnerPlan::Fields[i].key).get<std::string>();
            const auto missing = entry.Missing();
            node.status = !entry.enabled ? "Disabled" : missing.empty() ? "Configured" : "Missing";
            if (!missing.empty()) node.detail = "Missing " + missing;
            node.action = "Edit service";
        }
        if (preview) node.action = "Import example";
        for (const auto& link : links) if (link.first == node.id) node.links.push_back(link.second);
        model.nodes.push_back(std::move(node));
    }
    Check(model.nodes.size() == nodes.size());
    return model;
}
} // namespace PlanTopology

inline std::string PlanExamplePath() {
    const auto path = PlanTopology::Example().u8string();
    return std::string(path.begin(), path.end());
}

inline ::Utils::Topology::Model LoadPlanTopology(const std::string& path, bool preview) {
    try {
        if (preview) {
            const auto example = PlanExamplePath();
            OwnerPlan::Check(path.empty() || path == example);
            return PlanTopology::Build(OwnerPlan::Import::ReadSource(OwnerPlan::Import::Path(example)), true);
        }
        return PlanTopology::Build(PlanTopology::ReadPrivate(path), false);
    } catch (const std::exception&) {
        // JSON diagnostics and filesystem exceptions can contain private data.
        throw std::runtime_error(preview ? "Cannot load the bundled owner example."
                                         : "Check the private plan, permissions and installed catalog.");
    }
}
} // namespace CanvasCore::Client
