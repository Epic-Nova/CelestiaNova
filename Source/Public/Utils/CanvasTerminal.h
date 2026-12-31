#pragma once

#include "Core/ModuleAPI.h"
#include "Utils/TopologyModel.h"
#include "json.hpp"

#include <functional>

namespace Core {
// Shared by the UI and setup provider on the calling thread.
NOVA_CORE_API void SetCanvasGerman(bool enabled);
NOVA_CORE_API bool CanvasGerman();

using CanvasTick = std::function<nlohmann::json(const nlohmann::json&)>;

// A call owns the terminal until one action is selected. Callbacks run on the
// calling thread. They may return a partial display update or {"exit": "id"}.
// All ids and field values are untrusted input. Authorize in the owner module.
NOVA_CORE_API nlohmann::json RunCanvas(const nlohmann::json& model, CanvasTick onTick = {});

inline nlohmann::json CanvasGraph(const Utils::Topology::Model& graph) {
    auto nodes = nlohmann::json::array();
    for (const auto& n : graph.nodes) {
        nodes.push_back({{"id", n.id}, {"name", n.label}, {"layer", n.layer}, {"kind", n.kind},
                         {"host", n.host}, {"state", n.status}, {"detail", n.detail},
                         {"links", n.links}, {"action", n.action}});
    }
    return {{"kind", "graph"}, {"nodes", std::move(nodes)}, {"title", graph.title},
            {"subtitle", graph.subtitle}};
}
} // namespace Core
