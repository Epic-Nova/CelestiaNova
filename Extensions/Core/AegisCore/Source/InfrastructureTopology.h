#pragma once

#include "InfrastructureDashboard.h"
#include "Utils/TopologyModel.h"

#include <map>
#include <tuple>

namespace AegisDashboard::Infrastructure {

// Indices address the validated snapshot only. Synthetic navigation IDs
// contain a slash, which cannot occur in a published resource ID.
struct TopologyIndex {
    struct Target {
        int network;  // 1-based position in the existing network filter.
        std::string server, resource;
    };
    std::map<std::string, Target> targets;
    std::map<std::string, std::string> servers;

    Utils::Topology::Model Build(const Inventory& inventory, const std::string& scope) {
        targets.clear();
        servers.clear();
        Utils::Topology::Model model{"Network topology", scope, {}};
        if (inventory.networks.empty()) return model;

        const auto& networks = inventory.scope.at("networks");
        std::map<std::string, std::string> layers;
        std::map<std::string, int> positions;
        for (const auto& layer : {std::pair{"internal", "Internal"}, {"first", "First party"},
                                  {"second", "Second party"}, {"third", "Third party"}}) {
            for (std::size_t n = 0; n < inventory.networks.size(); ++n) {
                const auto& network = networks.at(n);
                if (network.at("party") != layer.first) continue;
                const auto& id = inventory.networks[n].first;
                const auto key = "network/" + id;
                const auto index = static_cast<int>(n + 1);
                layers.emplace(id, layer.second);
                positions.emplace(id, index);
                targets.emplace(key, Target{index, {}, {}});
                const auto label = SafeText(network.at("label").get<std::string>(), 160);
                model.nodes.push_back({key, label, layer.second, "Network",
                                       {}, "unknown", id, {}, "Browse network"});
            }
        }

        // Host names can repeat across sites or tenants. Only the Primary's
        // service and gateway observations carry a server association.
        std::map<std::tuple<std::string, std::string, std::string>, std::string> hosts;
        for (const auto& row : inventory.resources) {
            const auto& layer = layers.at(row.network);
            const auto network = positions.at(row.network);
            std::string host, site;
            if (row.id.rfind("mesh:", 0) == 0 && (row.section == "instances" || row.section == "gateways")) {
                for (const auto& [label, value] : row.attributes) {
                    if (value.empty() || value == "—" || value.size() > 256) continue;
                    if (label == "Host") host = value;
                    if (label == "Site") site = value;
                }
            }
            auto parent = "network/" + row.network;
            if (!host.empty()) {
                const auto [it, first] = hosts.try_emplace(std::make_tuple(row.network, site, host),
                                                           "host/" + std::to_string(hosts.size()));
                if (first) {
                    servers.emplace(it->second, host);
                    targets.emplace(it->second, Target{network, it->second, {}});
                    model.nodes.push_back({it->second, host, layer, "Server", host, "unknown",
                                           site.empty() ? row.network : site + " · " + row.network,
                                           {parent}, "Browse services"});
                }
                parent = it->second;
            }
            targets.emplace(row.id, Target{network, host.empty() ? std::string{} : parent, row.id});
            const auto label = !host.empty() && row.kind != row.name ? row.kind + " · " + row.name : row.name;
            model.nodes.push_back({row.id, label, layer, row.kind, host, row.status,
                                   SafeText(row.detail, 320), {parent},
                                   row.actions.empty() ? "View details" : "Open controls"});
        }
        model.subtitle += "   ·   " + std::to_string(servers.size()) +
                          (servers.size() == 1 ? " server" : " servers") + "   ·   " +
                          std::to_string(inventory.resources.size()) +
                          (inventory.resources.size() == 1 ? " resource" : " resources");
        return model;
    }
};

} // namespace AegisDashboard::Infrastructure
