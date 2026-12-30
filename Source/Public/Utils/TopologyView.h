#pragma once

#include "Utils/TopologyDiagram.h"
#include <chrono>
#include <deque>
#include <unordered_map>
#include <utility>

namespace Utils::Topology {

enum class Result { Ignored, Handled, Close, Open, Refresh, Controls };

// A view never owns deployment credentials or executes commands. The caller
// resolves the selection against the same snapshot and checks permission.
class View {
    using Clock = std::chrono::steady_clock;
    enum class HitKind { Item, Ring, Table, Detail, Related, Open, Back, Find, Refresh, Controls, Help, Trace, Previous };
    struct Hit { ftxui::Box box{}; HitKind type; int target; };
    Model data_;
    std::unordered_map<std::string, int> lookup_;
    std::vector<std::vector<int>> related_;
    std::vector<Ring> rings_;
    std::vector<int> matches_, layers_;
    std::vector<int> trail_;
    int origin_ = -1, guideRow_ = 0, guideCount_ = 0;
    std::deque<Hit> hits_;
    Diagram diagram_;
    int cursor_ = 0, relatedCursor_ = 0, page_ = 1, top_ = 0;
    bool list_ = false, details_ = false, help_ = false, finding_ = false, attention_ = false, chart_ = false;
    std::string query_;
    Clock::time_point changed_{};

    int Current() const { return matches_.empty() ? -1 : matches_[cursor_]; }
    void Select(int pos) {
        if (matches_.empty()) return;
        const int size = static_cast<int>(matches_.size());
        cursor_ = (pos % size + size) % size;
        relatedCursor_ = 0;
        changed_ = Clock::now();
    }
    void SelectItem(int id) {
        const auto it = std::find(matches_.begin(), matches_.end(), id);
        if (it != matches_.end()) Select(static_cast<int>(it - matches_.begin()));
    }
    void Filter() {
        const auto old = Current();
        matches_.clear();
        for (auto& ring : rings_) ring.nodes.clear();
        const auto needle = Lower(query_);
        for (int i = 0; i < static_cast<int>(data_.nodes.size()); ++i) {
            const auto& n = data_.nodes[i];
            if (origin_ >= 0 && origin_ != i &&
                !std::binary_search(related_[origin_].begin(), related_[origin_].end(), i)) continue;
            if (attention_ && !Attention(n)) continue;
            if (!needle.empty() && Lower(n.label+" "+n.id+" "+n.kind+" "+n.host+" "+n.layer+" "+n.status)
                                      .find(needle) == std::string::npos) continue;
            rings_[layers_[i]].nodes.push_back(i);
        }
        for (const auto& r : rings_) matches_.insert(matches_.end(), r.nodes.begin(), r.nodes.end());
        top_ = cursor_ = 0;
        SelectItem(old);
        relatedCursor_ = 0;
    }
    void CycleRing(int direction) {
        if (matches_.empty()) return;
        const int count = static_cast<int>(rings_.size());
        int layer = layers_[Current()];
        for (int i = 0; i < count; ++i) {
            layer = (layer + direction + count) % count;
            if (rings_[layer].nodes.empty()) continue;
            SelectItem(rings_[layer].nodes.front());
            return;
        }
    }
    void Trace() {
        if (origin_ < 0 && Current() < 0) return;
        origin_ = origin_ < 0 ? Current() : -1;
        query_.clear();
        attention_ = finding_ = false;
        Filter();
    }
    void Follow(int id, bool remember = true) {
        if (remember && Current() >= 0) {
            if (trail_.size() == 32) trail_.erase(trail_.begin());
            trail_.push_back(Current());
        }
        if (std::find(matches_.begin(), matches_.end(), id) == matches_.end()) {
            query_.clear();
            origin_ = -1;
            attention_ = false;
            Filter();
        }
        SelectItem(id);
    }
    void Previous() {
        if (trail_.empty()) return;
        const auto id = trail_.back();
        trail_.pop_back();
        Follow(id, false);
    }
    ftxui::Element Target(ftxui::Element body, HitKind type, int target = 0) {
        hits_.push_back({{}, type, target});
        return std::move(body) | ftxui::reflect(hits_.back().box);
    }
    ftxui::Element Key(const std::string& k, const std::string& hint, HitKind kind, int target = 0) {
        using namespace ftxui;
        return Target(hbox({text(" " + k) | color(Style::Focus) | ftxui::bold,
                            text(" " + hint + " ") | color(Style::Muted)}), kind, target);
    }
    ftxui::Element Table(int width, int height, bool wide) {
        using namespace ftxui;
        page_ = std::max(1, height - 1);
        const int count = static_cast<int>(matches_.size());
        // Keep a hovered row under the pointer. Scroll only at the viewport edge.
        top_ = std::clamp(std::clamp(top_, cursor_ - page_ + 1, cursor_), 0, std::max(0, count - page_));
        const auto statusWidth = width < 32 ? 0 : 13;
        const int layerWidth = wide && width >= 58 ? 16 : 0;
        const int hostWidth = wide && width >= 76 ? std::min(width / 4, 30) : 0;
        const int kindWidth = wide && width >= 106 ? 16 : 0;
        const int labelWidth = std::max(1, width - statusWidth - layerWidth - hostWidth - kindWidth - 5);
        auto col = [](const std::string& label, int cells) {
            return text(Fit(label, cells - 1)) | size(WIDTH, EQUAL, cells);
        };
        Elements table;
        const auto pos = std::to_string(cursor_ + 1) + "/" + std::to_string(count);
        if (wide) {
            Elements head{text("     "), col("Name", labelWidth)};
            if (layerWidth) head.push_back(col("Layer", layerWidth));
            if (kindWidth) head.push_back(col("Type", kindWidth));
            if (hostWidth) head.push_back(col("Host", hostWidth));
            if (statusWidth) head.push_back(col("State", statusWidth));
            table.push_back(hbox(std::move(head)) | color(Style::Muted) | bgcolor(Style::Raised));
        } else {
            table.push_back(hbox({text("  " + data_.nodes[Current()].layer) | ftxui::bold |
                                  color(LayerColor(layers_[Current()])) | xflex,
                                  text(pos + "  ") | color(Style::Muted)}) | bgcolor(Style::Raised));
        }
        for (int i = top_; i < std::min(count, top_ + page_); ++i) {
            const auto idx = matches_[i];
            const auto& item = data_.nodes[idx];
            const bool focus = i == cursor_;
            const auto ink = Attention(item) || wide ? StateColor(item) : LayerColor(layers_[idx]);
            Elements row{text(focus ? " › " : "   "), text(Symbol(item)+" ") | color(focus ? Style::Ink : ink),
                         col(item.label, labelWidth)};
            if (layerWidth) row.push_back(col(item.layer, layerWidth) | color(focus ? Style::Ink : LayerColor(layers_[idx])));
            if (kindWidth) row.push_back(col(item.kind, kindWidth));
            if (hostWidth) row.push_back(col(item.host, hostWidth));
            if (statusWidth) row.push_back(col(item.status, statusWidth) | color(focus ? Style::Ink : StateColor(item)));
            auto line = hbox(std::move(row));
            if (focus) line = line | color(Style::Ink) | bgcolor(Style::Focus) | ftxui::bold;
            table.push_back(Target(line, HitKind::Item, idx));
        }
        table.push_back(filler());
        return vbox(std::move(table)) | size(WIDTH, EQUAL, width) | bgcolor(Style::Surface);
    }

    ftxui::Element Inspector(int w, int h) {
        using namespace ftxui;
        const int id = Current();
        const auto& node = data_.nodes[id];
        const auto& nearby = related_[id];
        const int margin = w < 60 ? 1 : 3;
        const int room = w - 2 * margin;
        const auto key = [&](const std::string& name, const std::string& value) {
            return hbox({text(name) | color(Style::Muted) | size(WIDTH, EQUAL, 12),
                         text(Fit(value, room - 12)) | color(Style::Ice) | xflex});
        };
        const auto accent = LayerColor(layers_[id]);
        Elements lines;
        if (h >= 18) lines.push_back(text(""));
        lines.push_back(text(Fit(node.label, room)) | ftxui::bold | color(Style::Focus));
        lines.push_back(text(Symbol(node) + "  " + node.status) | color(StateColor(node)));
        if (h >= 18) lines.push_back(text(""));
        lines.push_back(key("Type", node.kind));
        if (!node.host.empty()) lines.push_back(key("Host", node.host));
        if (node.id.rfind("host/", 0) != 0 && node.id.rfind("network/", 0) != 0)
            lines.push_back(key("Identifier", node.id));
        if (!node.detail.empty()) {
            lines.push_back(text(""));
            lines.push_back(paragraph(node.detail) | color(Style::Muted));
        }
        if (!nearby.empty()) {
            lines.push_back(text(""));
            lines.push_back(text("Related  " + std::to_string(relatedCursor_ + 1) + "/" +
                                 std::to_string(nearby.size())) | color(accent) | ftxui::bold);
            const int rows = std::max(2, h - 14);
            const int first = std::max(0, std::min(relatedCursor_ - rows/2, static_cast<int>(nearby.size()) - rows));
            for (int i = first; i < std::min(first + rows, static_cast<int>(nearby.size())); ++i) {
                const auto& other = data_.nodes[nearby[i]];
                const bool current = i == relatedCursor_;
                const bool direct = std::find(node.links.begin(), node.links.end(), other.id) != node.links.end();
                const bool parent = [](const auto& id) {
                    return id.rfind("network/", 0) == 0 || id.rfind("host/", 0) == 0;
                }(direct ? other.id : node.id);
                const auto relation = parent ? (direct ? "Parent" : "Contains") : (direct ? "Requires" : "Used by");
                auto row = hbox({text(current ? " › " : "   "),
                    text(relation) | color(Style::Muted) | size(WIDTH, EQUAL, 12),
                    text(Fit(other.label, room - 30)) | xflex,
                    text("   " + Fit(other.layer, 12)) | color(LayerColor(layers_[nearby[i]]))});
                if (current) row = row | bgcolor(Style::Raised) | color(Style::Focus) | focus;
                lines.push_back(Target(row, HitKind::Related, nearby[i]));
            }
        }
        Elements keys;
        if (!node.action.empty()) keys.push_back(Target(text("  Enter  " + node.action + "  ") | color(Style::Ink) |
                                                      bgcolor(Style::Focus) | ftxui::bold, HitKind::Open));
        if (!nearby.empty() && w >= 62) keys.push_back(Key("↑↓  →", "Follow", HitKind::Related, nearby[relatedCursor_]));
        keys.push_back(filler());
        keys.push_back(Key("Esc", "Back", HitKind::Back));
        const auto gap = std::string(margin, ' ');
        Elements path{text(gap + "Details    /    ") | color(Style::Muted),
                      text(node.layer) | color(accent) | ftxui::bold, filler()};
        if (!trail_.empty())
            path.push_back(Key("←", Fit(data_.nodes[trail_.back()].label, w / 3), HitKind::Previous));
        return vbox({hbox(std::move(path)) | bgcolor(Style::Surface),
                     hbox({text(gap), vbox(std::move(lines)) | yframe | flex, text(gap)}) | flex,
                     separatorLight() | color(Style::Rule), hbox(std::move(keys)) | bgcolor(Style::Surface)});
    }

    ftxui::Element Guide() {
        using namespace ftxui;
        Elements guide;
        for (const auto& line : std::vector<std::pair<std::string,std::string>>{
            {"↑ ↓", "Move through the visible entries. A click opens details."},
            {"← →", "Jump between layers, from the core to the outer ring."},
            {"Tab", "Switch between the diagram and the full list."},
            {"Space", "Isolate this entry and its direct connections. Press again to reset."},
            {"/", "Find a name, layer, type, host or state. Enter keeps the filter."},
            {"!", "Show only items needing attention. Press again to clear."},
            {"Enter", "Inspect a node first. Its available action appears below."},
            {"↑ ↓  →", "Choose a related entry and follow it. Left retraces your steps."},
            {"R", "Reload the source. Changes require separate confirmation."},
            {"Esc", "Close details or clear a filter before leaving the view."}}) {
            auto row = hbox({text("  "+line.first) | size(WIDTH,EQUAL,13) | color(Style::Focus) | ftxui::bold,
                             paragraph(line.second) | xflex});
            if (static_cast<int>(guide.size()) == guideRow_) row = row | bgcolor(Style::Raised) | focus;
            guide.push_back(row);
        }
        guideCount_ = static_cast<int>(guide.size());
        return vbox({text("  Topology controls") | color(Style::Accent) | ftxui::bold, separatorLight() | color(Style::Rule),
                     vbox(std::move(guide)) | vscroll_indicator | yframe | flex,
                     hbox({Key("Esc", "Back", HitKind::Back), text("   ↑↓ Scroll") | color(Style::Muted)}) | bgcolor(Style::Surface)});
    }

public:
    void Set(Model data) {
        const auto previous = SelectedId();
        data_ = std::move(data);
        lookup_.clear();
        related_.assign(data_.nodes.size(), {});
        rings_.clear();
        layers_.clear();
        matches_.clear();
        hits_.clear();
        trail_.clear();
        origin_ = -1;
        cursor_ = relatedCursor_ = 0;
        help_ = details_ = finding_ = chart_ = attention_ = false;
        query_.clear();
        for (int i = 0; i < static_cast<int>(data_.nodes.size()); ++i) {
            const auto& node = data_.nodes[i];
            lookup_.emplace(node.id, i);
            auto it = std::find_if(rings_.begin(), rings_.end(), [&](const Ring& ring) {return ring.label == node.layer;});
            if (it == rings_.end()) {
                layers_.push_back(static_cast<int>(rings_.size()));
                rings_.push_back({node.layer, {}});
            } else layers_.push_back(static_cast<int>(it - rings_.begin()));
        }
        for (int i = 0; i < static_cast<int>(data_.nodes.size()); ++i) {
            for (const auto& link : data_.nodes[i].links) {
                const auto found = lookup_.find(link);
                if (found == lookup_.end() || found->second == i) continue;
                related_[i].push_back(found->second);
                related_[found->second].push_back(i);
            }
        }
        for (auto& edges : related_) {
            std::sort(edges.begin(), edges.end());
            edges.erase(std::unique(edges.begin(), edges.end()), edges.end());
        }
        Filter();
        const auto found = lookup_.find(previous);
        if (found != lookup_.end()) SelectItem(found->second);
    }
    std::string SelectedId() const { return Current() < 0 ? "" : data_.nodes[Current()].id; }
    bool Inspecting() const { return details_ || help_; }
    bool Finding() const { return finding_; }

    ftxui::Element Render(int reservedRows = 0) {
        using namespace ftxui;
        hits_.clear();
        const auto terminal = Terminal::Size();
        const int w = std::max(1, terminal.dimx);
        const int h = std::max(1, terminal.dimy - reservedRows);
        const auto content = [&]() -> Element {
            chart_ = false;
            if (help_) return Guide();
            if (details_ && Current() >= 0) return Inspector(w, h);
            const bool compact = w < 76;
            const bool filter = finding_ || !query_.empty() || attention_ || origin_ >= 0;
            const bool wide = list_ || w < 63 || h < 13;
            const auto title = Fit(data_.title, std::max(10, w / 3));
            Elements top{
                text("  " + title) | color(Style::Accent) | ftxui::bold,
                text("    " + Fit(data_.subtitle, w - string_width(title) - 25)) | color(Style::Muted) | xflex,
                Key("F2", "Controls", HitKind::Controls)
            };
            Elements body{hbox(std::move(top)) | bgcolor(Style::Surface)};
            if (filter) {
                const auto source = origin_ < 0 ? std::string{} : "Links · " + data_.nodes[origin_].label + "  ";
                body.push_back(hbox({text(attention_ ? "  ! " : "  / ") | color(Style::Notice),
                    text(source + query_ + (finding_ ? "▏" : "")) | xflex,
                    text("   " + std::to_string(matches_.size()) +
                         (matches_.size() == 1 ? " result" : " results") + "   Esc Clear  ") | color(Style::Muted)}));
            }
            if (matches_.empty()) {
                body.push_back(vbox({filler(), paragraph(data_.nodes.empty() ? "No entries in this snapshot." :
                    "Nothing matches this filter. Press Esc to clear it.") | color(Style::Muted) | hcenter, filler()}) | flex);
            } else {
                const auto current = Current();
                const auto layer = layers_[current];
                const auto& item = data_.nodes[current];
                Elements tabs;
                for (int i = 0; i < static_cast<int>(rings_.size()); ++i) {
                    const auto& r = rings_[i];
                    const int room = std::max(1, w / static_cast<int>(rings_.size()) - 1);
                    const std::string caption = Fit((layer == i ? " › " : "   ") + r.label +
                                                     " " + std::to_string(r.nodes.size()), room);
                    auto tab = text(caption) | color(r.nodes.empty() ? Style::Muted : LayerColor(i));
                    if (layer == i) tab = tab | bgcolor(Style::Raised) | ftxui::bold;
                    tabs.push_back(Target(tab, HitKind::Ring, i));
                }
                body.push_back(hbox(std::move(tabs)));
                const int rows = std::max(2, h - 5 - (filter ? 1 : 0));
                if (wide) body.push_back(Table(w, rows, true) | flex);
                else {
                    const int side = std::clamp(w * 36 / 100, 30, 52);
                    const auto age = std::chrono::duration<double>(Clock::now()-changed_).count();
                    auto map = diagram_.Render(w-side, rows, data_, rings_, layer, current, related_[current], age/1.1);
                    chart_ = true;
                    body.push_back(hbox({map, Table(side, rows, false)}) | flex);
                }
                body.push_back(hbox({text("  " + Fit(item.label,w / 3)) | ftxui::bold | color(Style::Ice),
                     text("   " + item.kind + (item.host.empty() ? "" : "   " + item.host)) | color(Style::Muted) | xflex,
                     text("  " + item.status + "  ") | color(StateColor(item))}) | bgcolor(Style::Raised));
                body.push_back(text("  " + Fit(item.detail, w - 4)) | color(Style::Muted));
            }
            Elements bar{Key("Enter", "Info", HitKind::Detail)};
            if (w >= 63 && h >= 13) bar.push_back(Key("Tab", wide ? "Map" : "List", HitKind::Table));
            bar.push_back(Key("/", "Find", HitKind::Find));
            if (!compact) bar.push_back(Key("R", "Reload", HitKind::Refresh));
            if (w >= 100) bar.push_back(Key("Space", origin_ < 0 ? "Links" : "All", HitKind::Trace));
            if (w >= 81) bar.push_back(text("  ↑↓ Move   ←→ Layer") | color(Style::Muted));
            bar.push_back(filler());
            bar.push_back(Key("?", "Help", HitKind::Help));
            bar.push_back(Key("Esc", "Back", HitKind::Back));
            body.push_back(hbox(std::move(bar)) | bgcolor(Style::Surface));
            return vbox(std::move(body));
        };
        return content() | color(Style::Ice) | bgcolor(Style::Ink) | flex;
    }

    Result Handle(ftxui::Event event) {
        using namespace ftxui;
        if (event == Event::Custom || event == Event::F6 || event == Event::F2) return Result::Ignored;
        const auto back = [&] {
            if (help_) help_ = false;
            else if (details_) { details_ = false; trail_.clear(); }
            else if (finding_ || !query_.empty() || attention_ || origin_ >= 0) {
                origin_ = -1;
                finding_ = attention_ = false;
                query_.clear();
                Filter();
            } else return Result::Close;
            return Result::Handled;
        };
        if (event == Event::Escape) return back();
        if (event.is_mouse()) {
            const auto& mouse = event.mouse();
            if (mouse.button == Mouse::WheelUp || mouse.button == Mouse::WheelDown)
                return Handle(mouse.button == Mouse::WheelUp ? Event::ArrowUp : Event::ArrowDown);
            const bool click = mouse.button == Mouse::Left && mouse.motion == Mouse::Pressed;
            for (const auto& hit : hits_) {
                if (!hit.box.Contain(mouse.x, mouse.y)) continue;
                if (hit.type == HitKind::Item && !details_ && !help_) {
                    if (Current() != hit.target) SelectItem(hit.target);
                    if (click) { finding_ = false; details_ = Current() >= 0; }
                    return Result::Handled;
                }
                if (!click) return Result::Handled;
                switch (hit.type) {
                    case HitKind::Ring:
                        if (!rings_[hit.target].nodes.empty()) SelectItem(rings_[hit.target].nodes.front());
                        break;
                    case HitKind::Table: list_ = !list_; break;
                    case HitKind::Detail: details_ = Current() >= 0; finding_ = false; break;
                    case HitKind::Related: Follow(hit.target); break;
                    case HitKind::Previous: Previous(); break;
                    case HitKind::Trace: Trace(); break;
                    case HitKind::Open: if (details_) return Result::Open; break;
                    case HitKind::Back: return back();
                    case HitKind::Find: finding_ = true; break;
                    case HitKind::Refresh: return Result::Refresh;
                    case HitKind::Controls: return Result::Controls;
                    case HitKind::Help: help_ = true; break;
                    default: break;
                }
                return Result::Handled;
            }
            if (chart_ && !help_ && !details_) {
                const int id = diagram_.Hit(mouse.x, mouse.y);
                if (id >= 0) {
                    if (id != Current()) SelectItem(id);
                    if (click) { finding_ = false; details_ = Current() >= 0; }
                }
            }
            return Result::Handled;
        }
        if (help_) {
            if (event == Event::Return || event == Event::Character('?') || event == Event::F1) help_ = false;
            if (event == Event::ArrowDown || event == Event::Tab) ++guideRow_;
            if (event == Event::ArrowUp || event == Event::TabReverse) --guideRow_;
            guideRow_ = std::clamp(guideRow_, 0, std::max(0, guideCount_ - 1));
            return Result::Handled;
        }
        if (finding_) {
            if (event == Event::Return) { finding_ = false; return Result::Handled; }
            if (event == Event::Backspace) {
                if (!query_.empty()) {
                    auto pos = query_.size()-1;
                    while (pos && (static_cast<unsigned char>(query_[pos]) & 192) == 128) --pos;
                    query_.erase(pos);
                }
                Filter();
                return Result::Handled;
            }
            if (event.is_character()) {
                if (query_.size() < 80) { query_ += event.character(); Filter(); }
                return Result::Handled;
            }
        }
        if (event == Event::Character('?') || event == Event::F1) { help_ = true; guideRow_ = 0; }
        else if (details_ && Current() >= 0) {
            const auto& nearby = related_[Current()];
            if (event == Event::ArrowLeft) { Previous(); return Result::Handled; }
            if (event == Event::Return && !data_.nodes[Current()].action.empty()) return Result::Open;
            if (!nearby.empty()) {
                const int count = static_cast<int>(nearby.size());
                if (event == Event::ArrowDown || event == Event::Tab) relatedCursor_ = (relatedCursor_ + 1) % count;
                if (event == Event::ArrowUp || event == Event::TabReverse) relatedCursor_ = (relatedCursor_ + count - 1) % count;
                if (event == Event::ArrowRight) Follow(nearby[relatedCursor_]);
            }
        } else if (event == Event::Return || event == Event::Character('i')) {
            details_ = Current() >= 0;
        } else if (event == Event::Tab || event == Event::TabReverse) { list_ = !list_; finding_ = false; }
        else if (event == Event::Character('/')) finding_ = true;
        else if (event == Event::Character(' ')) Trace();
        else if (event == Event::Character('!')) { attention_ = !attention_; Filter(); }
        else if (event == Event::Character('r') || event == Event::Character('R')) return Result::Refresh;
        else if (event == Event::ArrowLeft) CycleRing(-1);
        else if (event == Event::ArrowRight) CycleRing(1);
        else if (event == Event::ArrowDown) Select(cursor_ + 1);
        else if (event == Event::ArrowUp) Select(cursor_ - 1);
        else if (!matches_.empty()) {
            const int last = static_cast<int>(matches_.size())-1;
            if (event == Event::PageDown) Select(std::min(last, cursor_+page_));
            if (event == Event::PageUp) Select(std::max(0, cursor_-page_));
            if (event == Event::Home) Select(0);
            if (event == Event::End) Select(last);
        }
        return Result::Handled;
    }
};
} // namespace Utils::Topology
