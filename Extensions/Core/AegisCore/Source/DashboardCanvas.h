#pragma once

#include "NetworkDashboard.h"
#include "Utils/CanvasTerminal.h"
#include <algorithm>
#include <functional>
#include <set>
#include <string>

namespace AegisDashboard {

void RunDashboard(const Core::IAegisOperatorSession& session, bool mouse);
void RunMeshControls(const Core::IAegisOperatorSession& session, bool mouse);

// The Gateway can supply labels, options and values only. All action IDs
// are local, and each handler rechecks the signed-in generation on return.
namespace Canvas {
inline Json Form(const std::string& title, const std::string& subtitle,
                 const std::string& notice, bool mouse) {
    return {{"kind", "form"}, {"title", title}, {"subtitle", subtitle}, {"mouse", mouse},
            {"notice", notice}, {"items", Json::array()}};
}

inline void Action(Json& page, const std::string& id, const std::string& label,
                   const std::string& description = {}) {
    page["items"].push_back({{"id", id}, {"label", label}, {"description", description}});
}

inline std::string FieldId(std::size_t n) { return "field-" + std::to_string(n); }

inline Json& Field(Json& page, const std::string& id, const std::string& label,
                   const std::string& value, const std::string& type = "input") {
    page["items"].push_back({{"id", id}, {"label", label}, {"value", value}, {"type", type}});
    return page["items"].back();
}

inline void Select(Json& page, const std::string& id, const std::string& label,
                   const std::vector<std::string>& labels, int selected, bool notify = false) {
    if (labels.empty()) return;
    auto& field = Field(page, id, label, labels.at(selected), "select");
    field["options"] = labels;
    field["notify"] = notify;
}

inline std::string Value(const Json& reply, const std::string& id, const std::string& fallback = {}) {
    if (!reply.contains("values")) return fallback;
    return reply.at("values").value(id, fallback);
}

inline int Choice(const Json& reply, const std::string& id, const std::vector<std::string>& labels, int previous) {
    const auto value = Value(reply, id);
    const auto it = std::find(labels.begin(), labels.end(), value);
    return it == labels.end() ? previous : static_cast<int>(it - labels.begin());
}

// A selected label maps back to one validated record, even when two resources
// or actions share the same display name.
inline void Unique(std::vector<std::string>& labels) {
    std::set<std::string> seen;
    for (auto& label : labels) {
        const auto initial = label;
        unsigned n = 1;
        while (!seen.insert(label).second) label = initial + " (" + std::to_string(++n) + ")";
    }
}

using Tick = std::function<Json(const Json&)>;
inline Json Guarded(const Core::IAegisOperatorSession& session, std::uint64_t generation,
                    const Json& page, const Tick& tick = {}) {
    const auto valid = [&] { return generation && session.OperatorSessionGeneration() == generation; };
    if (!valid()) return {{"id", "expired"}};
    auto result = Core::RunCanvas(page, [&](const Json& current) -> Json {
        if (!valid()) return {{"exit", "expired"}};
        return tick ? tick(current) : Json::object();
    });
    if (!valid()) return {{"id", "expired"}};
    return result;
}
} // namespace Canvas
} // namespace AegisDashboard
