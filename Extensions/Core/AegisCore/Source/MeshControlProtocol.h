#pragma once

#include "ExtensionSpecific/IMeshOperator.h"
#include "NetworkDashboard.h"
#include <regex>
#include <set>

namespace AegisDashboard::Traffic {

struct Target {
    Core::MeshChange change;
    std::set<std::string> actions;
    std::string state, health;
    int weight = 0;
};

struct Inventory {
    std::uint64_t term = 0;
    std::string environment, deployment;
    std::vector<Target> targets;
};

inline bool Count(const Json& value, std::uint64_t max = UINT64_MAX) {
    return value.is_number_unsigned() && value.get<std::uint64_t>() > 0 && value.get<std::uint64_t>() <= max;
}

inline bool InScope(const Json& response, const Inventory& inventory) {
    return response.at("schema_version") == 1 && response.at("term") == inventory.term &&
           response.at("environment") == inventory.environment && response.at("deployment") == inventory.deployment;
}

// Display only fixed protocol fields. No server-supplied links, shell strings or widgets.
inline Inventory ReadInventory(const Json& response) {
    static const std::regex label("[a-z0-9][a-z0-9.-]{0,62}");
    auto require = [](bool valid) {
        if (!valid) throw std::invalid_argument("Invalid Mesh control result.");
    };
    Inventory inventory;
    const auto& targets = response.at("targets");
    require(response.at("schema_version") == 1 && Count(response.at("term")) && targets.is_array() && targets.size() <= 128);
    inventory.term = response.at("term").get<std::uint64_t>();
    inventory.environment = response.at("environment").get<std::string>();
    inventory.deployment = response.at("deployment").get<std::string>();
    require(std::regex_match(inventory.environment, label) && std::regex_match(inventory.deployment, label));
    std::set<std::pair<std::string, std::string>> seen;
    for (const auto& entry : targets) {
        Target item;
        auto& change = item.change;
        change.term = inventory.term;
        change.service = entry.at("service").get<std::string>();
        change.id = entry.at("id").get<std::string>();
        item.state = entry.at("state").get<std::string>();
        item.health = entry.at("health").get<std::string>();
        require(std::regex_match(change.service, label) && std::regex_match(change.id, label) &&
                std::regex_match(item.state, label) && std::regex_match(item.health, label) &&
                seen.emplace(change.service, change.id).second &&
                Count(entry.at("weight"), 100) && Count(entry.at("instance_revision")));
        change.revision = entry.at("instance_revision").get<std::uint64_t>();
        item.weight = entry.at("weight").get<int>();
        const auto& actions = entry.at("actions");
        require(actions.is_array() && actions.size() <= 3);
        for (const auto& action : actions) {
            require(action == "weight" || action == "offline" || action == "restore");
            require(item.actions.insert(action.get<std::string>()).second);
        }
        inventory.targets.push_back(std::move(item));
    }
    return inventory;
}

inline std::string Ticket(const Json& response, const Inventory& inventory, const Core::MeshChange& change) {
    static const std::regex token("[A-Za-z0-9_-]{43}");
    Json expected{{"action", "prepare"}, {"operation", change.operation}, {"service", change.service},
                  {"id", change.id}, {"term", change.term}, {"instance_revision", change.revision}};
    if (change.operation == "weight") expected["weight"] = change.weight;
    const auto ticket = response.at("ticket").get<std::string>();
    if (!InScope(response, inventory) || response.at("expires_in") != 30 ||
        response.at("proposal") != expected || !std::regex_match(ticket, token)) return {};
    return ticket;
}

inline bool Applied(const Json& response, const Inventory& inventory, const Core::MeshChange& change) {
    return InScope(response, inventory) && response.at("applied") == change.operation &&
           response.at("service") == change.service && response.at("id") == change.id &&
           Count(response.at("instance_revision")) && response.at("instance_revision") > change.revision &&
           response.at("state") == (change.operation == "offline" ? "offline" : "ready") &&
           (change.operation != "weight" || response.at("weight") == change.weight);
}

} // namespace AegisDashboard::Traffic
