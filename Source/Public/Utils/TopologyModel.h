#pragma once

#include <string>
#include <vector>

namespace Utils::Topology {
// A snapshot for display. Only the owner of the view may interpret an id
// as a target for a command. Links reference other nodes in this snapshot.
struct Node {
    std::string id, label, layer, kind, host, status, detail;
    std::vector<std::string> links;
    std::string action;
};

struct Model {
    std::string title, subtitle;
    std::vector<Node> nodes;
};
} // namespace Utils::Topology
