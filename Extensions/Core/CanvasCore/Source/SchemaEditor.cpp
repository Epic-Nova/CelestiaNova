#include "CanvasCore.h"
#include "json.hpp"

#include "Utils/ConsoleStyle.h"
#include <ftxui/component/component.hpp>
#include <ftxui/component/event.hpp>
#include <ftxui/component/screen_interactive.hpp>
#include <ftxui/dom/elements.hpp>

#include <algorithm>
#include <charconv>
#include <stdexcept>
#include <vector>

namespace {
using Json = nlohmann::json;
namespace Style = Utils::ConsoleStyle;

const Json& Resolve(const Json& schema, const Json& field) {
    if (!field.contains("$ref")) return field;
    const auto ref = field.at("$ref").get<std::string>();
    if (ref.rfind("#/$defs/", 0) != 0) throw std::invalid_argument("Expected a local schema definition.");
    return schema.at("$defs").at(ref.substr(8));
}

std::string Display(const Json& value) {
    if (value.is_array()) return "[" + std::to_string(value.size()) + "]";
    if (value.is_string()) return value.get<std::string>();
    return value.dump();
}

struct Page {
    Json* data;
    const Json* schema;
    std::string title;
    std::size_t selection = 0;

    std::vector<std::string> Fields() const {
        std::vector<std::string> fields;
        if (data->is_object()) {
            fields = schema->value("required", std::vector<std::string>{});
            for (const auto& entry : schema->at("properties").items())
                if (std::find(fields.begin(), fields.end(), entry.key()) == fields.end()) fields.push_back(entry.key());
        }
        return fields;
    }

    std::size_t Count() const {
        return data->is_array() ? data->size() : schema->at("properties").size();
    }
};
} // namespace

std::optional<std::string> CanvasCoreModule::EditCollection(const CanvasCore::CollectionRequest& request) {
    using namespace ftxui;
    const auto schema = Json::parse(request.schema);
    auto draft = Json::parse(request.document);
    auto& collection = draft.at(request.field);
    const auto& definition = schema.at("properties").at(request.field);
    if (!collection.is_array() || definition.at("type") != "array" || !request.validate)
        throw std::invalid_argument("Invalid schema editor request.");

    auto screen = ScreenInteractive::Fullscreen();
    auto quit = screen.ExitLoopClosure();
    // Only the active page mutates its own children. A parent array cannot
    // resize while any page holds a pointer to one of its elements.
    std::vector<Page> pages{{&collection, &definition, request.field}};
    enum class Mode { Browse, Field, Delete, Save, Discard };
    Mode mode = Mode::Browse;
    std::optional<std::string> submitted;
    std::string message, entry, field;
    InputOption inputOptions;
    inputOptions.multiline = false;
    auto input = Input(&entry, "Value", inputOptions);
    Style::InfoSheet info;
    std::vector<Box> hitRows;
    Box confirm{}, cancel{}, help{};
    bool reviewVisible = false;
    auto view = Renderer(input, [&]() -> Element {
        if (info.Visible()) return info.Render();
        const auto& page = pages.back();
        const auto fields = page.Fields();
        const bool array = page.data->is_array();
        std::string path = "  " + pages.front().title;
        for (std::size_t n = 1; n < pages.size(); ++n) path += "  ›  " + pages[n].title;
        const auto location = hbox({text(path) | color(Style::Accent) | ftxui::bold | xflex,
            text("  F1 Info  ") | color(Style::Focus) | reflect(help)}) | bgcolor(Style::Surface);
        if (mode == Mode::Save || mode == Mode::Discard || mode == Mode::Delete) {
            reviewVisible = true;
            const auto question = mode == Mode::Save ? "Publish the validated changes?" :
                                  mode == Mode::Delete ? "Delete the selected entry?" : "Discard the entire draft?";
            const auto explanation = mode == Mode::Save ? "This submits the whole draft to the service." :
                mode == Mode::Delete ? "Remove entry " + std::to_string(page.selection + 1) + " from the draft. Save to apply it." :
                std::string("All edits made in this session will be lost.");
            return vbox({Style::Header(request.title, "Review"), location, filler(),
                text(question) | color(Style::Focus) | ftxui::bold | hcenter,
                paragraph(explanation) | color(Style::Muted) | hcenter, text(""),
                hbox({text("  Esc  Go back  ") | bgcolor(Style::Raised) | reflect(cancel), text("   "),
                      text("  y  Confirm  ") | bgcolor(mode == Mode::Save ? Style::Focus : Style::Notice) |
                          color(Style::Ink) | ftxui::bold | reflect(confirm)}) | hcenter, filler()})
                    | color(Style::Ice) | bgcolor(Style::Ink) | flex;
        }
        Elements rows;
        hitRows.resize(page.Count());
        for (std::size_t i = 0; i < page.Count(); ++i) {
            std::string label, value;
            if (array) {
                label = std::to_string(i + 1);
                const auto& item = page.data->at(i);
                const auto& itemSchema = Resolve(schema, page.schema->at("items"));
                for (const auto& key : itemSchema.value("required", Json::array())) {
                    const auto name = key.get<std::string>();
                    value += (item.contains(name) ? Display(item.at(name)) : "…") + "   ";
                }
            } else {
                label = fields[i];
                const auto& property = Resolve(schema, page.schema->at("properties").at(label));
                if (page.data->contains(label)) value = Display(page.data->at(label));
                else value = property.contains("default") ? "default " + Display(property.at("default")) : "—";
            }
            auto row = hbox({text(i == page.selection ? " › " : "   "),
                text(label) | size(WIDTH, EQUAL, array ? 7 : 23), text(value) | xflex});
            if (i == page.selection) row = row | color(Utils::ConsoleStyle::Ink) | bgcolor(Utils::ConsoleStyle::Focus) | ftxui::bold | focus;
            rows.push_back(row | reflect(hitRows[i]));
        }
        if (rows.empty()) rows.push_back(text(" No entries. Press a to add one.") | dim);
        Elements body{
            Style::Header(request.title, "Schema editor"), location, separatorLight() | color(Style::Rule),
            vbox(std::move(rows)) | vscroll_indicator | yframe | flex, separator()};
        if (mode == Mode::Field) {
            const auto& property = Resolve(schema, page.schema->at("properties").at(field));
            if (property.contains("enum")) {
                std::string choices = "↑ ↓   ";
                for (const auto& option : property.at("enum")) {
                    const auto value = Display(option);
                    choices += (entry == value ? "[" + value + "]" : value) + "   ";
                }
                body.push_back(paragraph(choices));
            }
            body.push_back(hbox({text(field + "   "), input->Render() | flex}));
            body.push_back(text("Enter accept    Esc cancel    Empty clears an optional field") | dim);
        } else if (mode == Mode::Browse) {
            body.push_back(text(array ? "Enter open   a add   x remove   Esc back" : "Enter edit   Esc back"));
            body.push_back(text("s validate and save   q cancel") | dim);
        }
        if (!message.empty()) body.push_back(paragraph(message) | color(Utils::ConsoleStyle::Notice));
        return vbox(std::move(body)) | color(Utils::ConsoleStyle::Ice) | bgcolor(Utils::ConsoleStyle::Ink);
    });
    view = CatchEvent(view, [&](Event event) {
        if (info.Handle(event)) return true;
        auto& page = pages.back();
        const bool array = page.data->is_array();
        auto& pos = page.selection;
        auto& object = *page.data;
        const bool click = event.is_mouse() && event.mouse().button == Mouse::Left &&
                           event.mouse().motion == Mouse::Pressed;
        if (event == Event::F1 || (click && help.Contain(event.mouse().x, event.mouse().y))) {
            info.Show(request.title, {
                {"Path", "Follow the breadcrumb to see which collection and entry you are editing."},
                {"Browse", "Choose a row with ↑ and ↓ or click to open it. Esc goes up one level. In lists, a adds an entry and x removes the selected entry."},
                {"Fields", "Type a value or pick an option with ↑ and ↓. Enter accepts the value. Esc cancels this edit."},
                {"Review", "Press s to validate all changes or q to discard the draft. Only y or Confirm approves the displayed decision."}});
            return true;
        }
        if (mode == Mode::Browse && event.is_mouse()) {
            const auto& m = event.mouse();
            if (m.button == Mouse::WheelUp) event = Event::ArrowUp;
            else if (m.button == Mouse::WheelDown) event = Event::ArrowDown;
            else {
                for (std::size_t i = 0; i < std::min(hitRows.size(), page.Count()); ++i) {
                    if (!hitRows[i].Contain(m.x, m.y)) continue;
                    pos = i;
                    if (click) event = Event::Return;
                    break;
                }
                if (!click || event != Event::Return) return true;
            }
        }
        if (mode == Mode::Field) {
            if (event == Event::Escape) { mode = Mode::Browse; message.clear(); return true; }
            const auto& property = Resolve(schema, page.schema->at("properties").at(field));
            if (property.contains("enum") && (event == Event::ArrowUp || event == Event::ArrowDown)) {
                const auto& options = property.at("enum");
                const auto selected = std::find(options.begin(), options.end(), entry);
                if (options.empty()) return true;
                const auto count = options.size();
                const auto index = static_cast<std::size_t>(selected - options.begin());
                entry = Display(options.at(event == Event::ArrowUp ? (index + count - 1) % count :
                                           selected == options.end() ? 0 : (index + 1) % count));
                message.clear();
                return true;
            }
            if (event != Event::Return) return false;
            if (entry.empty()) {
                const auto required = page.schema->value("required", Json::array());
                if (std::find(required.begin(), required.end(), field) != required.end()) {
                    message = "A value is required.";
                    return true;
                }
                object.erase(field);
            } else if (property.value("type", "") == "integer") {
                std::uint32_t number = 0;
                const auto conversion = std::from_chars(entry.data(), entry.data() + entry.size(), number);
                if (conversion.ec != std::errc{} || conversion.ptr != entry.data() + entry.size() ||
                    number < property.value("minimum", 0u) || number > property.value("maximum", UINT32_MAX)) {
                    message = "Check the numeric range.";
                    return true;
                }
                object[field] = number;
            } else {
                if (property.contains("enum")) {
                    const auto& choices = property.at("enum");
                    if (std::find(choices.begin(), choices.end(), entry) == choices.end()) {
                        message = "Choose one of the listed values.";
                        return true;
                    }
                }
                object[field] = entry;
            }
            mode = Mode::Browse;
            message.clear();
            return true;
        }
        if (mode != Mode::Browse) {
            if (click && reviewVisible && cancel.Contain(event.mouse().x, event.mouse().y)) event = Event::Escape;
            else if (click && reviewVisible && confirm.Contain(event.mouse().x, event.mouse().y)) event = Event::Character('y');
            if (event == Event::Character('y')) {
                if (mode == Mode::Delete) {
                    object.erase(pos);
                    if (pos && pos == object.size()) --pos;
                } else {
                    if (mode == Mode::Save) submitted = draft.dump();
                    quit();
                }
            } else if (event != Event::Escape && event != Event::Character('n')) return true;
            reviewVisible = false;
            mode = Mode::Browse;
            return true;
        }
        message.clear();
        if (event == Event::ArrowUp && pos) --pos;
        else if (event == Event::ArrowDown && pos + 1 < page.Count()) ++pos;
        else if (event == Event::Home) pos = 0;
        else if (event == Event::End && page.Count()) pos = page.Count() - 1;
        else if (event == Event::Character('s')) {
            message = request.validate(draft.dump());
            if (message.empty()) mode = Mode::Save;
        } else if (event == Event::Character('q') || (event == Event::Escape && pages.size() == 1)) {
            mode = Mode::Discard;
        } else if (event == Event::Escape) pages.pop_back();
        else if (array && event == Event::Character('x') && !object.empty()) mode = Mode::Delete;
        else if (array && event == Event::Character('a')) {
            if (object.size() >= page.schema->value("maxItems", 4096u)) { message = "Collection full."; return true; }
            const auto& itemSchema = Resolve(schema, page.schema->at("items"));
            Json newItem = Json::object();
            for (const auto& prop : itemSchema.at("properties").items())
                if (Resolve(schema, prop.value()).value("type", "") == "array") newItem[prop.key()] = Json::array();
            object.push_back(std::move(newItem));
            pos = object.size() - 1;
            pages.push_back({&object.at(pos), &itemSchema, std::to_string(pos + 1)});
        } else if (event == Event::Return && page.Count()) {
            if (array) {
                pages.push_back({&object.at(pos), &Resolve(schema, page.schema->at("items")), std::to_string(pos + 1)});
            } else {
                field = page.Fields().at(pos);
                const auto& property = Resolve(schema, page.schema->at("properties").at(field));
                if (property.value("type", "") == "array") {
                    pages.push_back({&object.at(field), &property, field});
                } else {
                    entry = object.contains(field) ? Display(object.at(field)) : "";
                    mode = Mode::Field;
                    input->TakeFocus();
                }
            }
        }
        return true;
    });
    screen.Loop(view);
    return submitted;
}
