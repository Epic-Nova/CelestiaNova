#include "CanvasCore.h"
#include "Utils/ConsoleStyle.h"
#include "Utils/TopologyView.h"
#include "PlanTopology.h"
#include "ExtensionExplorer.h"
#include "HostAssignments.h"
#include "../../Agents/HTTPAgent/Source/IHTTPAgent.h"
#include "MenuSchema/CanvasMenuRuntime.h"
#include "Core/ExtensionRegistry.h"
#include "ExtensionSpecific/IAegisOperatorSession.h"
#include "ExtensionSpecific/ICanvasMenuBodyProvider.h"
#include "ExtensionSpecific/IExtensionCliProvider.h"
#include "ExtensionSpecific/IInfrastructurePlanner.h"
#include "ExtensionSpecific/INetworkClientSession.h"

#include <ftxui/component/component.hpp>
#include <ftxui/component/screen_interactive.hpp>
#include <ftxui/dom/elements.hpp>
#include <ftxui/dom/canvas.hpp>
#include <ftxui/screen/terminal.hpp>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <future>
#include <iostream>
#include <optional>
#include <sstream>
#include "NetworkDirectory.h"
#include "ServicePlan.h"

namespace {
using namespace ftxui;
using namespace CanvasCore::Client;
using namespace std::chrono_literals;
namespace fs = std::filesystem;
using Definition = CanvasCore::MenuSchema::FCanvasMenuDefinition;
namespace Theme = Utils::ConsoleStyle;

struct Item {
    std::string id, label, detail;
};

Element Panel(const std::string& title, const std::string& mode, Element body, const std::string& hint) {
    return vbox({
        Theme::Header(title, mode), separatorLight() | color(Theme::Rule), std::move(body) | flex,
        separatorLight() | color(Theme::Rule), text("  " + hint) | color(Theme::Muted) | bgcolor(Theme::Surface)
    }) | color(Theme::Ice) | bgcolor(Theme::Ink) | flex;
}

// Each home action owns one stop on the orbit. Redraw only on input or resize.
// The inner two arms follow the Epic Nova mark in a 2-by-4 dot terminal grid.
Element Orbit(int selected, int count, int columns, int rows) {
    return canvas(columns * 2, rows * 4, [=](Canvas& image) {
        constexpr double turn = 6.283185307179586;
        const double radius = std::min(rows * 1.33, columns * 0.41);
        const auto dot = [&](double x, double y, const Color& tint) {
            image.DrawPoint(columns + static_cast<int>(std::lround(x * radius)),
                            rows * 2 + static_cast<int>(std::lround(y * radius)), true, tint);
        };
        for (int step = 0; step < 480; ++step) {
            const double a = turn * step / 480;
            const double x = 2.14 * std::cos(a), y = 0.83 * std::sin(a) - 0.29 * x;
            dot(x, y, Theme::Rule);
            if (step % 6 == 0) dot(x * 1.09, y * 1.09, Theme::Rule);
        }
        for (int arm : {-1, 1}) {
            for (int step = 0; step < 180; ++step) {
                const double t = step / 180.0;
                const double a = 0.65 + 4.65 * t;
                const double r = 0.22 + 0.82 * t;
                const auto tint = t < 0.35 ? Theme::Focus : t < 0.7 ? Theme::Brand : Color::RGB(181, 60, 127);
                for (int n = 0; n < 6; ++n) {
                    const double width = n * 0.075 * std::sin(turn * t / 2);
                    dot(arm * (r + width) * std::cos(a), arm * (r + width) * std::sin(a), tint);
                }
            }
        }
        for (int i = 0; i < count; ++i) {
            const double a = turn * (i + 0.5) / count;
            const double x = 2.14 * std::cos(a), y = 0.83 * std::sin(a) - 0.29 * x;
            image.DrawPointCircleFilled(columns + static_cast<int>(std::lround(radius * x)),
                rows * 2 + static_cast<int>(std::lround(radius * y)), i == selected ? 3 : 1,
                i == selected ? Theme::Focus : Theme::Brand);
        }
    });
}

// A directory fetch is an explicit action. Startup and restoration only
// read already signed, unexpired data from the local cache.
std::string RefreshNetworks(Core::IHTTPAgent* agent, bool mouse) {
    if (!agent) return "Refresh requires HTTPAgent.";
    try {
        const auto origin = Core::NetworkDirectory::Trust("Configs/networks.json").origin;
        Core::SecureHttpsRequest request;
        request.url = origin + "/.well-known/celestia-networks.json";
        request.method = "GET";
        request.headers["Accept"] = "application/json";
        request.timeoutMs = 5000;
        request.maxResponseBytes = 65536;
        auto future = agent->DispatchSecureHttpsFuture(request);
        if (!future.valid()) return "Directory transport unavailable.";
        auto screen = ScreenInteractive::Fullscreen();
        screen.TrackMouse(mouse);
        Theme::Repaint repaint(screen);
        const auto timeout = std::chrono::steady_clock::now() + 6s;
        bool cancelled = false;
        auto view = Renderer([&] {
            return Panel("Connect to network", "Directory",
                         vbox({text("  Checking signed network list"), paragraph(origin)}),
                         "Esc to cancel");
        }) | CatchEvent([&](Event event) {
            if (event == Event::Escape) cancelled = true;
            if (cancelled || std::chrono::steady_clock::now() >= timeout ||
                future.wait_for(0ms) == std::future_status::ready) screen.Exit();
            return true;
        });
        screen.Loop(view);
        if (cancelled) return "Refresh cancelled.";
        if (future.wait_for(0ms) != std::future_status::ready) return "Directory timed out.";
        const auto response = future.get();
        if (!response.transportSucceeded || response.statusCode != 200)
            return "Directory unavailable. Only valid entries are shown.";
        const auto revision = UpdateDirectory(response.body, origin);
        return "Verified directory revision " + std::to_string(revision) + ".";
    } catch (const std::exception&) {
        return "Refresh failed. Check signature, validity, revision and cache access.";
    }
}

// Render only the visible rows. Their actual terminal boxes are used for both
// hover and click, so scrolling never applies an independent mouse offset.
std::string Pick(const std::string& title, const std::string& mode, const std::vector<Item>& items,
                 bool mouse, int& cursor, const std::string& notice = {}, const std::string& stats = {}) {
    if (items.empty()) return {};
    auto screen = ScreenInteractive::Fullscreen();
    screen.TrackMouse(mouse);
    std::string choice;
    const auto count = static_cast<int>(items.size());
    cursor = std::clamp(cursor, 0, count - 1);
    int top = 0, page = 1;
    std::vector<Box> boxes;
    const bool home = mode == "Local" && items.front().id == "connect";
    Theme::InfoSheet info;
    const auto accept = [&] { choice = items[cursor].id; screen.Exit(); };
    auto view = Renderer([&] {
        if (info.Visible()) return info.Render();
        const auto terminal = Terminal::Size();
        const bool narrow = terminal.dimx < 74;
        const int room = std::max(1, terminal.dimy - (narrow ? 13 : 7));
        const bool spaced = count <= 8 && room >= 2 * count;
        page = std::min(room, count);
        top = std::clamp(top, std::max(0, cursor - page + 1), std::min(cursor, count - page));
        boxes.resize(static_cast<std::size_t>(page));
        Elements list;
        for (int i = 0; i < page; ++i) {
            const bool current = i + top == cursor;
            const auto& item = items[i + top];
            auto cell = hbox({
                text((current ? "  › " : "    ") + item.label) | xflex,
                text(home ? "  " + std::to_string(i + top + 1) + "  " : "  ")
            });
            if (current) cell = cell | color(Theme::Ink) | bgcolor(Theme::Focus) | ftxui::bold;
            list.push_back(cell | reflect(boxes[i]));
            if (spaced && i + 1 < page) list.push_back(text(""));
        }
        const int left = std::min(home ? 38 : 46, terminal.dimx / 2);
        const int right = terminal.dimx - left - 7;
        const auto& item = items[cursor];
        Elements preview;
        if (home && !narrow && terminal.dimy >= 22 && notice.empty()) {
            const int height = std::min({18, terminal.dimy - 14, right / 3});
            preview.push_back(Orbit(cursor, count, std::min(76, right), height) | hcenter);
            preview.push_back(text(""));
        }
        preview.push_back(text(item.label) | color(Theme::Accent) | ftxui::bold);
        if (!narrow && terminal.dimy >= 20) preview.push_back(text(""));
        if (!notice.empty()) preview.push_back(paragraph(notice) | color(Theme::Notice));
        preview.push_back(paragraph(item.detail) | color(Theme::Muted));
        preview.push_back(filler());
        auto detail = vbox(std::move(preview)) | size(WIDTH, LESS_THAN, 73);
        auto rows = vbox(std::move(list));
        Elements rail{rows, filler()};
        if (home && !narrow && terminal.dimy >= 20 && !stats.empty()) {
            rail.push_back(text("  " + stats) | color(Theme::Muted));
            rail.push_back(text(""));
        }
        auto body = narrow
            ? vbox({rows, separatorLight() | color(Theme::Rule), hbox({text("  "), detail | flex, text(" ")}) | flex})
            : hbox({vbox(std::move(rail)) | size(WIDTH, EQUAL, left) | bgcolor(Theme::Surface),
                    text("   "), detail | flex, text("   ")});
        const std::string keys = terminal.dimx < 52 ? "↑↓ Move  Enter  Esc " :
            home && terminal.dimx >= 75 ? "↑↓ or 1–" + std::to_string(count) + " Select    Enter Open    Esc " :
            mode == "Device" ? "↑↓ Select    Enter Change    Esc " : "↑↓ Select    Enter Open    Esc ";
        return Panel(title, mode, vbox({text(""), body | flex}),
            keys + (home ? "Quit" : "Back") + "    " + std::to_string(cursor + 1) + "/" + std::to_string(count) +
            (terminal.dimx >= 68 ? "    F1 Info" : ""));
    });
    screen.Loop(CatchEvent(view, [&](Event event) {
        if (info.Handle(event)) return true;
        if (event == Event::F1 || event == Event::Character('?')) {
            info.Show(items[cursor].label, {{title, items[cursor].detail},
                {"Navigation", "Use the arrow keys to browse. Home and End jump to the beginning and end. Enter opens the selection."},
                {"Return", "Esc closes this view. The selection stays in place."}});
            return true;
        }
        if (event == Event::Escape) screen.Exit();
        else if (event == Event::Return) accept();
        else if (event == Event::ArrowDown || event == Event::Tab) cursor = (cursor + 1) % count;
        else if (event == Event::ArrowUp || event == Event::TabReverse) cursor = (cursor + count - 1) % count;
        else if (event == Event::PageDown) cursor = std::min(count - 1, cursor + page);
        else if (event == Event::PageUp) cursor = std::max(0, cursor - page);
        else if (event == Event::Home) cursor = 0;
        else if (event == Event::End) cursor = count - 1;
        else if (home && event.is_character() && event.character().size() == 1 &&
                 event.character()[0] >= '1' && event.character()[0] <= '9' &&
                 event.character()[0] - '1' < count) cursor = event.character()[0] - '1';
        else if (mouse && event.is_mouse()) {
            const auto& m = event.mouse();
            if (m.button == Mouse::WheelUp) cursor = std::max(0, cursor - 1);
            else if (m.button == Mouse::WheelDown) cursor = std::min(count - 1, cursor + 1);
            else for (std::size_t i = 0; i < boxes.size(); ++i) {
                if (boxes[i].Contain(m.x, m.y)) {
                    cursor = top + static_cast<int>(i);
                    if (m.button == Mouse::Left && m.motion == Mouse::Pressed) accept();
                    break;
                }
            }
        } else return false;
        return true;
    }));
    return choice;
}

struct Preferences {
    bool mouse = true;
    bool confirmLaunch = true;
    static fs::path Path() { return "Configs/client-options.json"; }

    void Read() {
        if (fs::is_symlink(Path().parent_path()) || fs::is_symlink(Path()))
            throw std::invalid_argument("Invalid preferences.");
        if (!fs::exists(Path())) return;
        if (!fs::is_regular_file(fs::symlink_status(Path())) || fs::hard_link_count(Path()) != 1 ||
            fs::file_size(Path()) > 4096)
            throw std::invalid_argument("Invalid preferences.");
        std::ifstream input(Path());
        const auto options = nlohmann::json::parse(input);
        const auto nextMouse = options.value("mouse", true);
        const auto nextConfirm = options.value("confirmLaunch", true);
        mouse = nextMouse;
        confirmLaunch = nextConfirm;
    }

    bool Save() const {
        try {
            const auto directory = Path().parent_path();
            fs::create_directories(directory);
            if (!fs::is_directory(fs::symlink_status(directory))) return false;
            const auto status = fs::symlink_status(Path());
            if (fs::exists(status) && (!fs::is_regular_file(status) || fs::hard_link_count(Path()) != 1))
                return false;
            const auto data = nlohmann::json{{"mouse", mouse}, {"confirmLaunch", confirmLaunch}}.dump(2) + "\n";
#ifndef _WIN32
            Core::PrivateDirectory::Lock lock(directory);
            Core::PrivateDirectory::Write(Path(), data);
#else
            const auto temporary = Path().wstring() + L".tmp";
            const auto file = CreateFileW(temporary.c_str(), GENERIC_WRITE, 0, nullptr, CREATE_NEW,
                                          FILE_ATTRIBUTE_NORMAL | FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
            if (file == INVALID_HANDLE_VALUE) return false;
            DWORD written = 0;
            const bool ok = WriteFile(file, data.data(), static_cast<DWORD>(data.size()), &written, nullptr)
                         && written == data.size() && FlushFileBuffers(file);
            if (!CloseHandle(file) || !ok || !MoveFileExW(temporary.c_str(), Path().c_str(),
                                                          MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH)) {
                DeleteFileW(temporary.c_str());
                return false;
            }
#endif
            return true;
        } catch (const std::exception&) { return false; }
    }
};

void Options(const Definition& schema, Preferences& prefs, Core::INetworkClientSession* session) {
    std::string notice;
    int index = 0;
    while (true) {
        std::vector<Item> settings;
        for (const auto& section : schema.Sections) for (const auto& field : section.Fields) {
            const bool enabled = field.Id == "rememberLogin" ? session && session->RememberLoginEnabled()
                                 : field.Id == "mouse" ? prefs.mouse : prefs.confirmLaunch;
            settings.push_back({field.Id, (enabled ? "[x] " : "[ ] ") + field.Label, field.Description});
        }
        settings.push_back({"back", "Back", "Return to the previous menu."});
        const auto choice = Pick(schema.Title, "Device", settings, prefs.mouse, index, notice);
        if (choice.empty() || choice == "back") return;
        notice.clear();
        if (choice == "rememberLogin") {
            if (!session || !session->SetRememberLogin(!session->RememberLoginEnabled()))
                notice = "KeyForge could not update login retention. Check your credential store.";
        } else {
            auto next = prefs;
            if (choice == "mouse") next.mouse = !prefs.mouse;
            if (choice == "confirmLaunch") next.confirmLaunch = !prefs.confirmLaunch;
            if (next.Save()) prefs = next;
            else notice = "Could not save your device settings.";
        }
    }
}

using Allowed = std::function<bool()>;

std::string ChoosePlan(const std::string& path, [[maybe_unused]] const std::string& selectedDraft) {
#ifdef __APPLE__
    // A typed path works in Terminal and over SSH. An untouched draft should
    // still let the operator choose a different download in the file dialog.
    if (!path.empty() && path != selectedDraft) return path;
    if (const auto* disabled = std::getenv("CELESTIA_DISABLE_DESKTOP_SESSION");
        disabled && std::string_view(disabled) == "1") return {};
    // The dialog returns data on stdout. No user path is substituted into AppleScript.
    auto* dialog = popen("/usr/bin/osascript -e 'try' "
                         "-e 'return POSIX path of (choose file with prompt \"Import an Ubuntu .infraboot plan\")' "
                         "-e 'on error number -128' -e 'return \"\"' -e 'end try'", "r");
    if (!dialog) throw std::runtime_error("File chooser unavailable");
    std::string file;
    char buffer[1024];
    while (std::fgets(buffer, sizeof(buffer), dialog)) file += buffer;
    if (pclose(dialog) != 0) throw std::runtime_error("File chooser failed");
    if (!file.empty() && file.back() == '\n') file.pop_back();
    return file;
#else
    return path;
#endif
}

void Plan(Core::IInfrastructurePlanner& planner, bool mouse, const Allowed& local) {
    auto screen = ScreenInteractive::Fullscreen();
    screen.TrackMouse(mouse);
    std::string workspace, file, selectedDraft, catalog = "local", offerings, message;
    if (const auto* configured = std::getenv("INFRA_CELESTIA_WORKSPACE")) workspace = configured;
    if (!workspace.empty()) {
        std::error_code ec;
        const auto saved = fs::u8path(workspace) / "owner.infraboot";
        if (fs::is_regular_file(fs::symlink_status(saved, ec))) {
            file = saved.string();
            selectedDraft = file;
            catalog = "owner";
            message = "Existing owner draft selected. Use Edit services to continue.";
        }
    }
    std::future<std::string> pending;
    Theme::InfoSheet info;
    Utils::Topology::View map;
    bool showingMap = false, editingFromMap = false;
    Box mapButton{}, pinButton{};
    const auto showMap = [&] {
        try {
            map.Set(LoadPlanTopology(file, file.empty()));
            showingMap = true;
        } catch (const std::exception&) {
            showingMap = false;
            message = file.empty() ? "Example unavailable. Import a plan or create one here." :
                "Map unavailable. Import a supported plan into your private workspace, then press F2.";
        }
    };
    showMap();
    const auto field = [](std::string& value, const std::string& title, const std::string& placeholder) {
        InputOption options;
        options.multiline = false;
        options.transform = [](InputState state) {
            return state.element | color(state.is_placeholder ? Theme::Muted : Theme::Ice) |
                   bgcolor(state.focused ? Theme::Raised : Theme::Surface);
        };
        auto input = Input(&value, placeholder, options);
        return Renderer(input, [title, input] {
            const auto focused = input->Focused();
            return vbox({text("  " + title) | color(focused ? Theme::Focus : Theme::Muted),
                         hbox({text(focused ? "› " : "  ") | color(Theme::Brand), input->Render() | xflex})});
        });
    };
    const auto submit = [&](bool create) {
        if (pending.valid() || !local()) return;
        message = create ? "Creating the plan…" : "Validating the plan…";
        pending = std::async(std::launch::async, [&, create, workspace, file, catalog, offerings] {
            return create ? planner.CreateInfrastructurePlan(workspace, file, catalog, offerings)
                          : planner.PreviewInfrastructurePlan(workspace, file, catalog);
        });
    };
    int page = 0, selected = 0;
    std::optional<Core::OwnerAction> requested;
    auto* setup = dynamic_cast<Core::IOwnerServerSetup*>(&planner);
    const auto importFile = [&](bool example) {
        if (pending.valid() || !local()) return;
        try {
            const auto chosen = example ? PlanExamplePath() : ChoosePlan(file, selectedDraft);
            if (chosen.empty()) {
                message = "No file selected. Your draft is unchanged.";
                return;
            }
            if (!local()) return;
            file = OwnerPlan::ImportOwnerPlan(workspace, chosen);
            selectedDraft = file;
            catalog = "owner";
            offerings.clear();
            const auto missing = OwnerPlan::Draft(fs::u8path(file)).Incomplete();
            message = "Plan imported. " + std::to_string(missing) +
                      " incomplete services. Use Edit services to review your copy.";
            if (example) showMap();
        } catch (const std::exception&) {
            message = "Import failed. Check the owner plan and private workspace (0700). Use a new folder for a different draft.";
        }
    };
    const auto runSetup = [&](Core::OwnerAction action) {
        if (pending.valid() || !local()) return;
        if (!setup || catalog != "owner" || file.empty()) {
            message = "Import an Ubuntu owner plan before setup. A compatible CoreOrchestrator is required.";
            return;
        }
#ifndef _WIN32
        try {
            workspace = OwnerPlan::SetupWorkspace(workspace);
        } catch (const std::exception&) {
            message = "Choose your own private workspace (0700), without symbolic links.";
            return;
        }
#endif
        try {
            const OwnerPlan::Draft checked(fs::u8path(file));
            if (action == Core::OwnerAction::SetupServer && checked.Incomplete()) {
                for (const auto& service : checked.services) {
                    const auto missing = service.Missing();
                    if (missing.empty()) continue;
                    message = "Setup paused. " + service.id + " / Missing " + missing +
                              ". Edit services or disable unused apps. F3 pins Git commits.";
                    break;
                }
                return;
            }
            requested = action;
            screen.Exit();
        } catch (const std::exception&) {
            message = "Check your private .infraboot file and import it again if needed.";
        }
    };
    std::unique_ptr<OwnerPlan::Draft> draft;
    std::vector<std::string> names;
    auto fields = Container::Tab({}, &selected);
    auto services = Menu(&names, &selected);
    const auto discard = [&] {
        page = 0;
        message = "Draft discarded. File unchanged.";
        if (editingFromMap) showMap();
        editingFromMap = false;
    };
    const auto edit = [&] {
        if (pending.valid() || !local()) return;
        if (catalog != "owner" || file.empty()) {
            message = "Use trusted catalog owner and an absolute .infraboot path. Create the plan first.";
            return;
        }
        try {
            fields->DetachAllChildren();
            draft = std::make_unique<OwnerPlan::Draft>(fs::u8path(file));
            names.resize(draft->services.size());
            selected = 0;
            for (auto& service : draft->services) {
                if (editingFromMap && service.id == map.SelectedId())
                    selected = static_cast<int>(fields->ChildCount());
                Components controls{Checkbox("Enabled", &service.enabled)};
                for (std::size_t n = 0; n < OwnerPlan::Fields.size(); ++n) {
                    const auto& spec = OwnerPlan::Fields[n];
                    controls.push_back(field(service.values[n], spec.label, spec.hint));
                }
                fields->Add(Container::Vertical(std::move(controls)));
            }
            message.clear();
            page = 1;
            services->TakeFocus();
        } catch (const std::exception&) {
            message = "Cannot edit this file. Select an owner plan in your own folder with no symbolic links (chmod 600).";
        }
    };
    const auto save = [&] {
        if (!local() || !draft) return;
        try {
            const bool normalized = draft->Save();
            page = 0;
            message = std::string(normalized ? "Draft saved. Review normalized Git and domain fields. " : "Draft saved. ") +
                      "Incomplete services " + std::to_string(draft->Incomplete()) +
                      ". Select Validate plan to check the catalog and dependencies.";
            if (editingFromMap) showMap();
            editingFromMap = false;
        } catch (const std::exception&) {
            message = "Save failed. Check source values, permissions and external file changes.";
        }
    };
    auto planActions = Container::Horizontal({
        Button("Create new plan", [&] { submit(true); }, Theme::Action()),
        Button("Validate plan", [&] { submit(false); }, Theme::Action()),
        Button("Edit services", edit, Theme::Action())});
    auto ownerActions = Container::Horizontal({
        Button("Import .infraboot", [&] { importFile(false); }, Theme::Action()),
#ifndef _WIN32
        Button("Prepare files", [&] { runSetup(Core::OwnerAction::PrepareFiles); }, Theme::Action()),
        Button("Set up server", [&] { runSetup(Core::OwnerAction::SetupServer); }, Theme::Action()),
#endif
        Button("Back", [&] { screen.Exit(); }, Theme::Action())});
    auto form = Container::Vertical({
        field(workspace, "Workspace", "Absolute directory"),
        field(file, "Plan file", "Absolute .infraboot path"),
        field(catalog, "Trusted catalog", "local, owner or trusted HTTPS origin"),
        field(offerings, "Offerings for a new plan", "Leave blank for owner. Local example: cdn,storage-api"),
        planActions, ownerActions
    });
    auto columns = Container::Horizontal({services, fields});
    auto actions = Container::Horizontal({Button("Save draft", save, Theme::Action()), Button("Discard", discard, Theme::Action(true))});
    auto editor = Container::Vertical({columns, actions});
    auto pages = Container::Tab({form, editor}, &page);
    auto view = Renderer(pages, [&] {
        if (info.Visible()) return info.Render();
        if (showingMap) {
            const auto width = Terminal::Size().dimx;
            return vbox({Theme::Header("Plan", "Infrastructure Boot"),
                map.Render(3),
                text("  " + Utils::Topology::Fit(message.empty()
                     ? "F2   Import .infraboot, create a plan or set up a server" : message, width - 3))
                    | color(message.empty() ? Theme::Muted : Theme::Notice),
                separatorLight() | color(Theme::Rule)}) | bgcolor(Theme::Ink) | flex;
        }
        if (page == 1) {
            for (std::size_t n = 0; n < names.size(); ++n) {
                const auto& row = draft->services[n];
                names[n] = row.id + (!row.enabled ? "  off" : row.Missing().empty() ? "" : "  *");
            }
            const auto& service = draft->services.at(selected);
            const auto missing = service.Missing();
            const auto status = !service.enabled ? "Disabled" :
                missing.empty() ? "All fields entered" : "Missing " + missing;
            return Panel("Edit services", "Owner plan", vbox({
                paragraph(service.id + "  /  " + status) | color(missing.empty() ? Theme::Accent : Theme::Notice),
                paragraph(service.values[0].find("/tree/") != std::string::npos
                    ? "Clear Commit, save, then use F3 Pin Git to import the folder and revision."
                    : "Build in the selected folder. Environment files stay outside Git. F3 pins saved sources in Controls.") | color(Theme::Muted),
                hbox({services->Render() | vscroll_indicator | yframe | size(WIDTH, LESS_THAN, 30),
                      separatorLight() | color(Theme::Muted), fields->Render() | yframe | flex}) | flex,
                paragraph(message) | color(Theme::Notice), actions->Render()}),
                Terminal::Size().dimx < 70 ? "↑↓ Service  Tab Move  Esc Discard" :
                    "↑↓ Service    Enter Edit    Tab Move    * Incomplete    Esc Discard");
        }
        if (pending.valid() && pending.wait_for(0ms) == std::future_status::ready) {
            try { message = pending.get(); }
            catch (...) { message = "Plan failed. Check the workspace, file and trusted catalog."; }
        }
        Elements lines;
        std::istringstream input(message);
        for (std::string line; std::getline(input, line);) lines.push_back(paragraph(line));
        const auto terminal = Terminal::Size();
        const bool roomy = terminal.dimy >= 25;
        Elements sections;
        if (roomy) sections.push_back(text(""));
        for (std::size_t n = 0; n < 4; ++n) {
            sections.push_back(form->ChildAt(n)->Render());
            if (roomy) sections.push_back(text(""));
        }
        if (!roomy && terminal.dimy >= 20) sections.push_back(text(""));
        for (const auto& group : {planActions, ownerActions}) {
            if (terminal.dimx >= 56) sections.push_back(group->Render());
            else {
                Elements row;
                for (std::size_t i = 0; i < group->ChildCount(); ++i)
                    row.push_back(group->ChildAt(i)->Render());
                sections.push_back(hflow(std::move(row)));
            }
            if (roomy) sections.push_back(text(""));
        }
        auto contents = vbox({vbox(std::move(sections)) | yframe | flex_shrink, separatorLight() | color(Theme::Rule),
#ifdef __APPLE__
                  paragraph("Ubuntu 22.04 · Enter an absolute path or choose a file on import.") | color(Theme::Accent),
#else
                  paragraph("Ubuntu 22.04 · Enter an absolute Plan file path before importing.") | color(Theme::Accent),
#endif
                  vbox(std::move(lines)) | flex});
        if (terminal.dimx >= 78) contents = hbox({text("  "), contents | flex, text("  ")});
        auto controls = hbox({text("  F2  Service map  ") | reflect(mapButton) | color(Theme::Focus) | ftxui::bold,
#ifndef _WIN32
                              text(" F3  Pin Git  ") | reflect(pinButton) | color(Theme::Accent) | ftxui::bold,
#endif
                              text(terminal.dimx >= 86 ? "    Tab Move    Enter Select    F1 Info    Esc Back" :
                                   " Tab Move   Esc Back") | color(Theme::Muted)}) | bgcolor(Theme::Surface);
        return vbox({Theme::Header("Plan", "Infrastructure Boot"), separatorLight() | color(Theme::Rule),
                     contents | flex, separatorLight() | color(Theme::Rule), controls})
                     | color(Theme::Ice) | bgcolor(Theme::Ink) | flex;
    });
    auto controls = CatchEvent(view, [&](Event event) {
        if (!local()) { screen.Exit(); return true; }
        if (pending.valid()) return event != Event::Custom;
        if (info.Handle(event)) return true;
        if (page == 0 && (event == Event::F2 || (!showingMap && event.is_mouse() &&
                event.mouse().button == Mouse::Left && event.mouse().motion == Mouse::Pressed &&
                mapButton.Contain(event.mouse().x, event.mouse().y)))) {
            if (showingMap) showingMap = false;
            else showMap();
            return true;
        }
        if (showingMap) {
            using R = Utils::Topology::Result;
            switch (map.Handle(event)) {
                case R::Close: screen.Exit(); break;
                case R::Controls: showingMap = false; break;
                case R::Refresh: showMap(); break;
                case R::Open:
                    showingMap = false;
                    if (file.empty()) importFile(true);
                    else {
                        editingFromMap = true;
                        edit();
                        if (page != 1) editingFromMap = false;
                    }
                    break;
                default: break;
            }
            return true;
        }
#ifndef _WIN32
        if (page == 0 && (event == Event::F3 || (event.is_mouse() && event.mouse().button == Mouse::Left &&
            event.mouse().motion == Mouse::Pressed && pinButton.Contain(event.mouse().x, event.mouse().y)))) {
            runSetup(Core::OwnerAction::PinGit);
            return true;
        }
#endif
        if (event == Event::F1) {
            info.Show("Plan", {
                {"Service map", "F2 opens the selected plan. When no file is selected the bundled Ubuntu example is read-only until you choose Import example."},
                {"Your workspace", "Choose an absolute folder you own with mode 0700. Import .infraboot copies the plan into a private draft."},
                {"Edit services", "Supply the Git source and pinned revision, then review the build, domain and environment path. An asterisk marks incomplete entries."},
                {"Pin Git", "Save the draft, then use F3 in Controls. GitHub tree URLs select a subfolder. Matching sources share a lookup. Existing commits stay pinned."},
                {"Setup", "Prepare files creates local templates. Set up server asks for confirmation before contacting the host."}});
            return true;
        }
        // FTXUI wraps Tab inside each horizontal group. Keep a single focus
        // order through all fields and both action rows instead.
        if (page == 0 && (event == Event::Tab || event == Event::TabReverse)) {
            Components order;
            for (std::size_t n = 0; n < 4; ++n) order.push_back(form->ChildAt(n));
            for (const auto& group : {planActions, ownerActions})
                for (std::size_t n = 0; n < group->ChildCount(); ++n) order.push_back(group->ChildAt(n));
            for (std::size_t n = 0; n < order.size(); ++n) {
                if (!order[n]->Focused()) continue;
                const auto step = event == Event::Tab ? 1 : order.size() - 1;
                order[(n + step) % order.size()]->TakeFocus();
                return true;
            }
        }
        if (page == 1) {
            if (event == Event::Escape) { discard(); return true; }
            if (services->Focused() && event == Event::TabReverse) {
                actions->ChildAt(1)->TakeFocus();
                return true;
            }
            if (services->Focused() && (event == Event::Return || event == Event::ArrowRight || event == Event::Tab)) {
                fields->ActiveChild()->ChildAt(0)->TakeFocus();
                return true;
            }
            if (fields->Focused()) {
                const auto group = fields->ActiveChild();
                if (event == Event::Tab && group->ActiveChild() == group->ChildAt(OwnerPlan::Fields.size())) {
                    actions->ChildAt(0)->TakeFocus();
                    return true;
                }
                if (event == Event::TabReverse && group->ActiveChild() == group->ChildAt(0)) {
                    services->TakeFocus();
                    return true;
                }
            }
            if (actions->Focused() && event == Event::Tab && actions->ChildAt(1)->Focused()) {
                services->TakeFocus();
                return true;
            }
            if (actions->Focused() && event == Event::TabReverse && actions->ChildAt(0)->Focused()) {
                fields->ActiveChild()->ChildAt(OwnerPlan::Fields.size())->TakeFocus();
                return true;
            }
        }
        if (event == Event::Escape) { screen.Exit(); return true; }
        return false;
    });
    while (local()) {
        requested.reset();
        {
            Theme::Repaint poll(screen);
            screen.Loop(controls);
        }
        if (!requested || !setup || !local()) return;
        // Leave the alternate screen and stop the input loop before handing
        // the terminal to the installer. Resume the same draft afterwards.
        switch (setup->RunOwnerAction(*requested, workspace, file)) {
            case Core::OwnerSetupResult::Completed:
                message = *requested == Core::OwnerAction::PrepareFiles
                    ? "Workspace ready. Complete owner.json, env/ and secrets/ before server setup."
                    : *requested == Core::OwnerAction::PinGit
                    ? "Git review complete. Check the commits and build folders in Edit services."
                    : "Server setup complete. Keep your WireGuard profile private.";
                break;
            case Core::OwnerSetupResult::Cancelled:
                message = "Setup cancelled. Your draft is still available.";
                break;
            default:
                message = "Setup stopped. Check the last terminal message before retrying.";
                break;
        }
        std::cout << '\n' << message << "\nPress Enter to return to Plan." << std::flush;
        std::string line;
        if (!std::getline(std::cin, line)) return;
    }
}

// Admin views are native remote-only components. They never enter the generic
// extension dispatcher or follow action targets from an installed schema.
bool NetworkView(Core::INetworkClientSession& session, Core::ICanvasMenuBodyProvider& provider,
                 const Allowed& authorized, bool mouse) {
    bool dashboard = false;
    for (;;) {
        auto screen = ScreenInteractive::Fullscreen();
        screen.TrackMouse(mouse);
        const bool showDashboard = dashboard && authorized();
        auto body = provider.BuildCanvasMenuBody(showDashboard ? "aegis_network_dashboard" : "aegis_login");
        if (!body) { session.DisconnectNetwork(); return false; }
        bool switchPage = false, disconnect = false, quit = false;
        auto open = [&] {
            if (showDashboard || authorized()) { switchPage = true; screen.Exit(); }
        };
        auto controls = Container::Horizontal({
            Maybe(Button(showDashboard ? "Network" : "Dashboard", open, Theme::Action()),
                  [&] { return showDashboard || authorized(); }),
            Button("Disconnect", [&] { disconnect = true; screen.Exit(); }, Theme::Action()),
            Button("Quit", [&] { quit = true; screen.Exit(); }, Theme::Action(true)),
        });
        auto page = Container::Vertical({body, controls});
        auto view = Renderer(page, [&] {
            if (showDashboard && !authorized()) return text("Access expired. Sign in again.");
            return Panel(showDashboard ? "Dashboard" : "Connect to network", "Mesh",
                vbox({paragraph(session.NetworkStatus()) | color(Theme::Accent), body->Render() | flex, controls->Render()}),
                "Tab Move    F6 Switch panes    Enter Select    Esc Back");
        });
        Theme::Repaint poll(screen);
        screen.Loop(CatchEvent(view, [&](Event event) {
            if (showDashboard && !authorized()) { switchPage = true; screen.Exit(); return true; }
            // Nested FTXUI containers wrap Tab within the active group.
            // Keep the connection controls reachable from every form.
            if (event == Event::F6) {
                if (controls->Focused() && body->Focusable()) body->TakeFocus();
                else {
                    for (std::size_t n = 0; n < controls->ChildCount(); ++n) {
                        if (!controls->ChildAt(n)->Focusable()) continue;
                        controls->ChildAt(n)->TakeFocus();
                        break;
                    }
                }
                return true;
            }
            if (event == Event::Escape) {
                if (showDashboard && body->OnEvent(event)) return true;
                switchPage = showDashboard;
                disconnect = !showDashboard;
                screen.Exit();
                return true;
            }
            return false;
        }));
        if (disconnect) session.DisconnectNetwork();
        if (!switchPage) return quit;
        dashboard = !showDashboard;
    }
}

std::string Kind(std::string path) {
    std::replace(path.begin(), path.end(), '\\', '/');
    if (path.find("Extensions/Services/") != std::string::npos) return "Service";
    if (path.find("Extensions/Orchestrators/") != std::string::npos) return "Orchestrator";
    return "Extension";
}

} // namespace

bool CanvasCoreModule::RunCanvasMenuLoop(const std::string& startMenuId, std::string& outError) {
    using namespace CanvasCore::Client;
    outError.clear();
    Definition home, options;
    if (!GetMenuDefinition("canvascore::main", home) || !GetMenuDefinition("canvascore::options", options)) {
        outError = "CanvasCore requires its main and options menu definitions.";
        return false;
    }
    auto& registry = Core::ExtensionRegistry::Instance();
    const auto load = [&](const std::string& id) -> IExtensionInterface* {
        try {
            if (!registry.IsExtensionLoaded(id) && !registry.LoadExtensionById(id)) return nullptr;
            return registry.GetLoadedExtensionInstance(id);
        } catch (...) { return nullptr; }
    };
    auto* identity = registry.GetLoadedExtensionInstance("aegiscore");
    auto* session = dynamic_cast<Core::INetworkClientSession*>(identity);
    auto* provider = dynamic_cast<Core::ICanvasMenuBodyProvider*>(identity);
    auto* auth = dynamic_cast<Core::IAegisOperatorSession*>(identity);

    Preferences prefs;
    std::string notice;
    try { prefs.Read(); } catch (...) { notice = "Check Configs/client-options.json. Using device defaults."; }
    std::vector<Core::NetworkEndpoint> networks;
    try { networks = Core::LoadNetworkCatalog(); }
    catch (...) { notice = "Check networks.json and network-directory.json. Network access disabled."; }

    const auto connected = [&] { return startMenuId == "meshcore_main" || GetCanvasStatusPill().ModeLabel == "CLIENT"; };
    const auto authenticated = [&] { return auth && auth->OperatorSessionGeneration() != 0; };
    const auto authorized = [&] {
        return session && session->IsNetworkAdmin() && authenticated() &&
               KnownEndpoint(networks, session->NetworkId(), session->GatewayOrigin());
    };
    const auto hasNetwork = [&] { return session && !session->NetworkId().empty(); };
    const auto local = [&] { return !connected() && !hasNetwork() && !authenticated(); };
    std::vector<std::string> assignments;
    if (startMenuId != "meshcore_main") {
        try { assignments = HostAssignments(Responsibilities_); }
        catch (...) { outError = "Check responsibility, service status, role profile and Fleet journal files."; return false; }
        for (const auto& id : assignments) if (!registry.GetExtensionDescriptor(id)) {
            outError = "Assigned extension unavailable: " + id;
            return false;
        }
    }

    std::vector<Item> actions;
    for (const auto& section : home.Sections) for (const auto& field : section.Fields)
        actions.push_back({field.DefaultValue, field.Label, field.Description});
    const auto describe = [&](const Core::ExtensionDescriptor& descriptor) {
        const auto kind = Kind(registry.GetExtensionDescriptorPath(descriptor.id));
        const auto details = descriptor.longDescription.empty() ? descriptor.description : descriptor.longDescription;
        return Item{descriptor.id, descriptor.name, kind + "  ·  " + descriptor.id + "  ·  " + descriptor.version +
            (registry.IsExtensionLoaded(descriptor.id) ? "  ·  Loaded. " : "  ·  Available. ") + details};
    };
    const auto chooseNetwork = [&] {
        if (!provider || !auth || !session || networks.empty()) {
            notice = "Network login requires AegisCore and a valid network catalogue.";
            return false;
        }
        int index = 0;
        while (true) {
            std::vector<Item> choices;
            try {
                networks = Core::LoadNetworkCatalog();
                for (const auto& network : networks)
                    choices.push_back({"network:" + network.id, network.label, network.gateway +
                        "    Sign in with a network administrator account."});
                if (fs::exists(Core::NetworkDirectory::PinPath("Configs/networks.json"))) {
                    const auto origin = Core::NetworkDirectory::Trust("Configs/networks.json").origin;
                    choices.push_back({"refresh", "Refresh trusted networks",
                        "Fetch and verify the signed Second-Party list from " + origin + "."});
                }
            } catch (const std::exception&) {
                networks.clear();
                notice = "Check networks.json and network-directory.json. Network access disabled.";
                return false;
            }
            choices.push_back({"options", "Options", "Configure secure login retention on this device."});
            choices.push_back({"back", "Back", "Leave network selection."});
            const auto chosen = Pick("Connect to network", "Sign in", choices, prefs.mouse, index, notice);
            if (chosen.empty() || chosen == "back") return false;
            if (chosen == "options") { Options(options, prefs, session); continue; }
            if (chosen == "refresh") {
                notice = RefreshNetworks(dynamic_cast<Core::IHTTPAgent*>(load("httpagent")), prefs.mouse);
                index = 0;
                continue;
            }
            const auto& network = networks.at(static_cast<std::size_t>(index));
            if (session->SelectNetwork(network.id, network.gateway, session->RememberLoginEnabled())) {
                notice.clear();
                return true;
            }
            notice = session->NetworkStatus();
            // The chosen origin is set before asynchronous login can begin.
            // A failed start must not leave the local menu in a pending session.
            session->DisconnectNetwork();
        }
    };

    bool selected = hasNetwork();
    const auto openExtension = [&](const std::string& id, bool confirm) {
        if (!local()) return;
        if (id == "meshcore" || id == "aegiscore") { selected = chooseNetwork(); return; }
        if (id == "canvascore") { Options(options, prefs, session); return; }
        const auto* entry = registry.GetExtensionDescriptor(id);
        if (!entry) { notice = "Extension unavailable."; return; }
        const auto descriptor = *entry;
        if (confirm && !registry.IsExtensionLoaded(id)) {
            int cursor = 0;
            if (Pick(descriptor.name, "Start extension", {{"back", "Cancel", "Return without starting this extension."},
                    {"open", "Start", "Load " + id + " and its dependencies on this device."}},
                     prefs.mouse, cursor) != "open" || !local()) return;
        }
        auto* instance = load(id);
        if (!instance) { notice = "Could not start " + id + ". Check dependencies and logs."; return; }
        if (!local()) return;
        const auto menu = Runtime_->GetDefaultMenuIdForExtension(id);
        if (!menu.empty() && Runtime_->GetMenuOwnerExtensionId(menu) == id) {
            RunExtensionMenu(menu, notice, prefs.mouse, local);
        } else CanvasCore::ExtensionExplorer::Run<Item>(descriptor, *instance, prefs.mouse, local, Pick, Plan);
    };

    int cursor = 0, explorerCursor = 0;
    for (;;) {
        // Check for a restored session before exposing any local actions.
        const bool admin = authorized();
        const auto mode = ResolveMode(connected() || selected, authenticated(), admin, assignments.size());
        if (mode == Mode::Network || mode == Mode::SignIn) {
            if (!session || !provider || !auth || networks.empty()) {
                outError = "Mesh mode requires AegisCore and a valid network catalogue.";
                return false;
            }
            if (!selected && !authenticated() && !chooseNetwork()) return true;
            if (NetworkView(*session, *provider, authorized, prefs.mouse)) return true;
            selected = false;
            continue;
        }
        if (mode == Mode::Single) {
            notice.clear();
            openExtension(assignments.front(), false);
            if (selected || !local()) continue;
            outError = notice;
            return outError.empty();
        }
        if (mode == Mode::Multiple) {
            std::vector<Item> roles;
            for (const auto& id : assignments) {
                if (const auto* descriptor = registry.GetExtensionDescriptor(id)) roles.push_back(describe(*descriptor));
                else { outError = "Assigned extension unavailable: " + id; return false; }
            }
            const auto id = Pick("Responsibilities", "Managed host", roles, prefs.mouse, cursor, notice);
            if (id.empty()) return true;
            notice.clear();
            openExtension(id, false);
            continue;
        }
        const auto stats = std::to_string(registry.ListExtensionDescriptors().size()) + " extensions   ·   " +
            std::to_string(networks.size()) + (networks.size() == 1 ? " network" : " networks");
        const auto choice = Pick(home.Title, "Local", actions, prefs.mouse, cursor, notice, stats);
        if (choice.empty() || choice == "quit") return true;
        if (!local()) continue;
        notice.clear();
        if (choice == "connect") selected = chooseNetwork();
        else if (choice == "options") Options(options, prefs, session);
        else if (choice == "plan") {
            auto* planner = dynamic_cast<Core::IInfrastructurePlanner*>(load("coreorchestrator"));
            if (planner && local()) Plan(*planner, prefs.mouse, local);
            else notice = "Plan requires CoreOrchestrator with Infrastructure Boot support.";
        } else if (choice == "extensions") {
            while (local() && !selected) {
                std::vector<Item> items;
                for (const auto& descriptor : registry.ListExtensionDescriptors()) items.push_back(describe(descriptor));
                std::sort(items.begin(), items.end(), [](const Item& a, const Item& b) { return a.label < b.label; });
                const auto id = Pick("Extensions", "Local", items, prefs.mouse, explorerCursor, notice);
                notice.clear();
                if (id.empty()) break;
                openExtension(id, prefs.confirmLaunch);
            }
        }
    }
}
