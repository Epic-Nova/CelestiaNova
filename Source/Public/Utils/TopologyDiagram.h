#pragma once

#include "Utils/ConsoleStyle.h"
#include "Utils/TopologyModel.h"
#include <ftxui/dom/canvas.hpp>
#include <ftxui/screen/string.hpp>
#include <algorithm>
#include <array>
#include <cctype>
#include <cmath>
#include <vector>

namespace Utils::Topology {
namespace Style = ::Utils::ConsoleStyle;

inline std::string Fit(const std::string& value, int width) {
    if (width <= 0) return {};
    if (ftxui::string_width(value) <= width) return value;
    std::string result;
    for (const auto& glyph : ftxui::Utf8ToGlyphs(value)) {
        const int cells = ftxui::string_width(glyph);
        if (width <= cells) break;
        result += glyph;
        width -= cells;
    }
    return result + "…";
}

inline std::string Lower(std::string value) {
    for (auto& ch : value) ch = static_cast<char>(std::tolower(static_cast<unsigned char>(ch)));
    return value;
}

inline ftxui::Color LayerColor(int index) {
    static const std::array<ftxui::Color, 4> palette{
        ftxui::Color::RGB(128, 222, 243), ftxui::Color::RGB(167, 146, 255),
        ftxui::Color::RGB(227, 139, 252), ftxui::Color::RGB(255, 140, 180)};
    return palette[static_cast<std::size_t>(index) % palette.size()];
}

inline bool Attention(const Node& node) {
    const auto value = Lower(node.status);
    return value == "missing" || value == "warning" || value == "degraded" ||
           value == "offline" || value == "unhealthy" || value == "failed" || value == "error";
}

inline ftxui::Color StateColor(const Node& node) {
    const auto state = Lower(node.status);
    if (state == "missing" || state == "warning" || state == "degraded") return Style::Notice;
    if (Attention(node)) return Style::Failure;
    if (state == "healthy" || state == "configured" || state == "online") return Style::Success;
    return Style::Muted;
}

inline std::string Symbol(const Node& node) {
    if (Attention(node)) return "!";
    const auto state = Lower(node.status);
    if (state == "disabled" || state == "unknown") return "○";
    return "◆";
}

struct Ring {
    std::string label;
    std::vector<int> nodes;
};

// Coordinates are terminal cells here, 2 x 4 dot samples in the drawing.
// Labels and markers share one hit map, including after a resize.
class Diagram {
    struct Spot { int id, x, y, layer; };
    struct Label { int left, right, y, id; };
    std::vector<Label> hits_;
    ftxui::Box bounds_{};

public:
    int Hit(int x, int y) const {
        if (!bounds_.Contain(x, y)) return -1;
        x -= bounds_.x_min;
        y -= bounds_.y_min;
        for (const auto& h : hits_)
            if (h.y == y && x >= h.left && x <= h.right) return h.id;
        return -1;
    }

    ftxui::Element Render(int w, int h, const Model& model, const std::vector<Ring>& rings,
                          int active, int selected, const std::vector<int>& adjacent, double pulse) {
        using namespace ftxui;
        hits_.clear();
        // Allocate only one screen of positions, even for thousands of hosts.
        // On a dense ring page around the selection. The list always has all entries.
        std::vector<Spot> points;
        const double turn = 6.283185307179586;
        const int cx = w / 2, cy = h / 2;
        const int radius = std::min(w - 6, 2 * h - 4);
        const int depth = static_cast<int>(rings.size());
        for (int l = 0; l < depth; ++l) {
            const auto& group = rings[l].nodes;
            if (group.empty()) continue;
            const double r = radius * (l + 1.0) / depth;
            const int count = static_cast<int>(group.size());
            const int limit = std::min(count, std::max(2, static_cast<int>(r * 0.63)));
            const int offset = l == active ? static_cast<int>(std::find(group.begin(), group.end(), selected) - group.begin()) : 0;
            const int start = std::max(0, std::min(count - limit, offset - limit / 2));
            for (int i = 0; i < limit; ++i) {
                const double angle = turn * i / limit - 0.39 - 0.88 * l;
                points.push_back({group[start + i], cx + static_cast<int>(std::lround(0.5 * r * std::cos(angle))),
                                  cy + static_cast<int>(std::lround(0.25 * r * std::sin(angle))), l});
            }
        }
        auto chart = canvas(w * 2, h * 4, [=, &model](Canvas& image) {
            const int midX = cx * 2 + 1, midY = cy * 4 + 2;
            for (int l = depth - 1; l >= 0; --l) {
                const double r = radius * (l + 1.0) / depth;
                const auto tint = LayerColor(l);
                const int samples = std::max(52, static_cast<int>(r * 9));
                for (int i = 0; i < samples; ++i) {
                    const double a = turn * i / samples;
                    const double x = std::cos(a), y = std::sin(a);
                    auto dot = [&](double distance, Color color) {
                        image.DrawPoint(midX + static_cast<int>(std::lround(x * distance)),
                                        midY + static_cast<int>(std::lround(y * distance)), true, color);
                    };
                    if (l == active) {
                        dot(r, tint);
                        if (i % 3 == 0) dot(r - 2, tint);
                        if (i % 11 == 0) dot(r + 2, tint);
                    } else if (i % 3 != 1) dot(r, i % 16 < 5 ? tint : Style::Rule);
                    if (l == depth - 1 && i % 7 == 0) dot(r + 3, Style::Rule);
                }
            }

            // Only draw edges that exist in the source snapshot. Short pulse
            // follows the operator's selection along these links, never a timer
            // that implies live traffic on an unconnected plan.
            const auto origin = std::find_if(points.begin(), points.end(), [=](Spot p) { return p.id == selected; });
            if (origin != points.end()) {
                for (const auto& p : points) {
                    if (std::find(adjacent.begin(), adjacent.end(), p.id) == adjacent.end()) continue;
                    const int dx = (p.x - origin->x) * 2, dy = (p.y - origin->y) * 4;
                    const int steps = std::max(std::abs(dx), std::abs(dy));
                    for (int i = 1; i < steps; i += 2) {
                        image.DrawPoint(origin->x * 2 + 1 + dx * i / steps, origin->y * 4 + 2 + dy * i / steps,
                                        true, pulse < 1 && std::abs(i - pulse * steps) < 3 ? Style::Ice : Style::Brand);
                    }
                }
            }
            image.DrawText(cx * 2, cy * 4, "✦", Style::Ice);
            for (const auto& p : points) {
                if (p.id == selected) continue;
                const auto& n = model.nodes[p.id];
                image.DrawText(p.x * 2, p.y * 4, Symbol(n), Attention(n) ? StateColor(n) : LayerColor(p.layer));
            }
            for (const auto& p : points) {
                if (p.id != selected) continue;
                image.DrawText(p.x * 2, p.y * 4, "◉", Style::Focus);
            }
            for (const auto& entry : hits_) {
                if (entry.right == entry.left) continue;
                const bool current = entry.id == selected;
                const auto label = Fit(model.nodes[entry.id].label, entry.right - entry.left - 1);
                image.DrawText(entry.left * 2, entry.y * 4, " " + label + " ", [=](Cell& cell) {
                    cell.background_color = current ? Style::Focus : Style::Ink;
                    cell.foreground_color = current ? Style::Ink : Style::Ice;
                    cell.bold = current;
                });
            }
        });
        // Reserve all nodes first so no caption hides a different target.
        std::stable_sort(points.begin(), points.end(), [=](Spot a, Spot b) {
            const auto rank = [=](Spot p) { return p.id == selected ? 0 : p.layer == active ? 1 : 2; };
            return rank(a) < rank(b);
        });
        for (const auto& p : points) hits_.push_back({p.x, p.x, p.y, p.id});
        for (const auto& p : points) {
            if (p.layer != active && h < 17 && p.id != selected) continue;
            const auto& name = model.nodes[p.id].label;
            const int limit = std::min({string_width(name), p.id == selected ? 22 : 14, w / 3});
            const int sign = p.x < cx ? -1 : 1;
            for (const int side : {sign, -sign}) {
                int left = side < 0 ? p.x - limit - 2 : p.x + 1;
                const int right = left + limit + 1;
                if (left < 0 || right >= w || (p.y == cy && left <= cx && right >= cx)) continue;
                if (std::any_of(hits_.begin(), hits_.end(), [=](Label l) {
                    return p.y == l.y && left <= l.right && right >= l.left;
                })) continue;
                hits_.push_back({left, right, p.y, p.id});
                break;
            }
        }
        return chart | size(WIDTH, EQUAL, w) | size(HEIGHT, EQUAL, h) | reflect(bounds_);
    }
};
} // namespace Utils::Topology
