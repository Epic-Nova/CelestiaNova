#include "CanvasCore.h"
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
#include <ftxui/screen/terminal.hpp>
#include <atomic>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <future>
#include <iostream>
#include <optional>
#include <sstream>
#include <thread>
#include "NetworkDirectory.h"
#include "ServicePlan.h"

namespace {
using namespace ftxui;
using namespace CanvasCore::Client;
using namespace std::chrono_literals;
namespace fs = std::filesystem;
using Definition = CanvasCore::MenuSchema::FCanvasMenuDefinition;
const auto Ink = Color::RGB(11, 20, 33);
const auto Ice = Color::RGB(233, 241, 251);
const auto Muted = Color::RGB(151, 176, 202);
const auto Accent = Color::RGB(91, 217, 209);
const auto Notice = Color::RGB(249, 191, 102);

struct Item {
    std::string id, label, detail;
};

// Periodic repaint only while the user is waiting on asynchronous work.
// Never run a terminal callback after the screen has been destroyed.
class Repaint {
    std::atomic<bool> stop_{false};
    std::thread worker_;
public:
    explicit Repaint(ScreenInteractive& screen) : worker_([this, &screen] {
        while (!stop_.load()) {
            std::this_thread::sleep_for(250ms);
            if (!stop_.load()) screen.PostEvent(Event::Custom);
        }
    }) {}
    ~Repaint() { stop_ = true; worker_.join(); }
};

Element Panel(const std::string& title, const std::string& mode, Element body, const std::string& hint) {
    return vbox({
        hbox({text("  Celestia Nova") | ftxui::bold | color(Accent), text("  /  ") | color(Muted),
              text(title) | ftxui::bold, filler(), text(mode + "  ") | color(Accent)}),
        separatorLight() | color(Muted), std::move(body) | flex,
        separatorLight() | color(Muted), text("  " + hint) | color(Muted)
    }) | color(Ice) | bgcolor(Ink) | borderRounded | color(Muted) | flex;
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
        Repaint repaint(screen);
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
                 bool mouse, int& cursor, const std::string& notice = {}) {
    if (items.empty()) return {};
    auto screen = ScreenInteractive::Fullscreen();
    screen.TrackMouse(mouse);
    std::string choice;
    const auto count = static_cast<int>(items.size());
    cursor = std::clamp(cursor, 0, count - 1);
    int top = 0, page = 1;
    std::vector<Box> boxes;
    const auto accept = [&] { choice = items[cursor].id; screen.Exit(); };
    auto view = Renderer([&] {
        const auto terminal = Terminal::Size();
        const bool narrow = terminal.dimx < 74;
        page = std::clamp(terminal.dimy - (narrow ? 15 : 9), 1, count);
        top = std::clamp(top, std::max(0, cursor - page + 1), std::min(cursor, count - page));
        boxes.resize(static_cast<std::size_t>(page));
        Elements list;
        for (int i = 0; i < page; ++i) {
            const bool current = i + top == cursor;
            auto cell = hbox({text(current ? "  › " : "    "), text(items[i + top].label), filler()});
            list.push_back((current ? cell | color(Ink) | bgcolor(Accent) | ftxui::bold : cell) | reflect(boxes[i]));
        }
        auto rows = vbox(std::move(list));
        auto detail = vbox({
            text(items[cursor].label) | color(Accent) | ftxui::bold,
            paragraph(items[cursor].detail),
            filler(),
            paragraph(notice) | color(Notice),
        });
        auto body = narrow ? vbox({rows, separatorLight(), detail | flex})
                           : hbox({rows | size(WIDTH, EQUAL, std::min(44, terminal.dimx / 2)),
                                   separatorLight() | color(Muted), text("  "), detail | flex, text("  ")});
        return Panel(title, mode, vbox({text(""), body | flex}),
            "↑↓ Select    Enter Open    Esc Back    " + std::to_string(cursor + 1) + "/" + std::to_string(count));
    });
    screen.Loop(CatchEvent(view, [&](Event event) {
        if (event == Event::Escape) screen.Exit();
        else if (event == Event::Return) accept();
        else if (event == Event::ArrowDown || event == Event::Tab) cursor = (cursor + 1) % count;
        else if (event == Event::ArrowUp || event == Event::TabReverse) cursor = (cursor + count - 1) % count;
        else if (event == Event::PageDown) cursor = std::min(count - 1, cursor + page);
        else if (event == Event::PageUp) cursor = std::max(0, cursor - page);
        else if (event == Event::Home) cursor = 0;
        else if (event == Event::End) cursor = count - 1;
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
        if (!fs::exists(Path())) return;
        if (!fs::is_regular_file(fs::symlink_status(Path())) || fs::file_size(Path()) > 4096)
            throw std::invalid_argument("Invalid preferences.");
        std::ifstream input(Path());
        const auto options = nlohmann::json::parse(input);
        mouse = options.value("mouse", true);
        confirmLaunch = options.value("confirmLaunch", true);
    }

    bool Save() const {
        std::error_code ec;
        fs::create_directories(Path().parent_path(), ec);
        if (ec || fs::is_symlink(Path(), ec)) return false;
        std::ofstream output(Path());
        output << nlohmann::json{{"mouse", mouse}, {"confirmLaunch", confirmLaunch}}.dump(2) << '\n';
        output.close();
        return static_cast<bool>(output);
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

std::string ChoosePlan(const std::string& path) {
#ifdef __APPLE__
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
    std::string workspace, file, catalog = "local", offerings, message;
    if (const auto* configured = std::getenv("INFRA_CELESTIA_WORKSPACE")) workspace = configured;
    if (!workspace.empty()) {
        std::error_code ec;
        const auto saved = fs::u8path(workspace) / "owner.infraboot";
        if (fs::is_regular_file(fs::symlink_status(saved, ec))) {
            file = saved.string();
            catalog = "owner";
            message = "Existing owner draft selected. Use Edit services to continue.";
        }
    }
    std::future<std::string> pending;
    const auto field = [](std::string& value, const std::string& title, const std::string& placeholder) {
        InputOption options;
        options.multiline = false;
        auto input = Input(&value, placeholder, options);
        return Renderer(input, [title, input] {
            return vbox({text("  " + title) | color(Accent), hbox({text("  "), input->Render() | flex})});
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
    const auto importPlan = [&] {
        if (pending.valid() || !local()) return;
        try {
            const auto chosen = ChoosePlan(file);
            if (chosen.empty()) {
                message = "No file selected. Your draft is unchanged.";
                return;
            }
            if (!local()) return;
            file = OwnerPlan::ImportOwnerPlan(workspace, chosen);
            catalog = "owner";
            offerings.clear();
            const auto missing = OwnerPlan::Draft(fs::u8path(file)).Incomplete();
            message = "Plan imported. " + std::to_string(missing) +
                      " incomplete services. Use Edit services to review your copy.";
        } catch (const std::exception&) {
            message = "Import failed. Check the owner plan and workspace. Use a new folder for a different draft.";
        }
    };
    const auto runSetup = [&](Core::OwnerAction action) {
        if (pending.valid() || !local()) return;
        if (!setup || catalog != "owner" || file.empty()) {
            message = "Import an Ubuntu owner plan before setup. A compatible CoreOrchestrator is required.";
            return;
        }
        try {
            const OwnerPlan::Draft checked(fs::u8path(file));
            if (action == Core::OwnerAction::SetupServer && checked.Incomplete()) {
                message = "Setup paused. Open Edit services to complete or disable the entries marked *.";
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
            draft->Save();
            page = 0;
            message = "Draft saved. Incomplete services " + std::to_string(draft->Incomplete()) +
                      ". Select Validate plan to check the catalog and dependencies.";
        } catch (const std::exception&) {
            message = "Save failed. Check source values, permissions and external file changes.";
        }
    };
    auto planActions = Container::Horizontal({
        Button("Create new plan", [&] { submit(true); }),
        Button("Validate plan", [&] { submit(false); }),
        Button("Edit services", edit)});
    auto ownerActions = Container::Horizontal({
        Button("Import .infraboot", importPlan),
#ifndef _WIN32
        Button("Prepare files", [&] { runSetup(Core::OwnerAction::PrepareFiles); }),
        Button("Set up server", [&] { runSetup(Core::OwnerAction::SetupServer); }),
#endif
        Button("Back", [&] { screen.Exit(); })});
    auto form = Container::Vertical({
        field(workspace, "Workspace", "Absolute directory"),
        field(file, "Plan file", "Absolute .infraboot path"),
        field(catalog, "Trusted catalog", "local, owner or trusted HTTPS origin"),
        field(offerings, "Offerings for a new plan", "Leave blank for owner. Local example: cdn,storage-api"),
        planActions, ownerActions
    });
    auto columns = Container::Horizontal({services, fields});
    auto actions = Container::Horizontal({Button("Save draft", save), Button("Discard", discard)});
    auto editor = Container::Vertical({columns, actions});
    auto pages = Container::Tab({form, editor}, &page);
    auto view = Renderer(pages, [&] {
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
                paragraph(service.id + "  /  " + status) | color(missing.empty() ? Accent : Notice),
                text("  Environment file is a path under the workspace. Its contents stay private.") | color(Muted),
                hbox({services->Render() | vscroll_indicator | yframe | size(WIDTH, LESS_THAN, 30),
                      separatorLight() | color(Muted), fields->Render() | yframe | flex}) | flex,
                paragraph(message) | color(Notice), actions->Render()}),
                "↑↓ Service    Enter Edit    Tab Move    * Incomplete    Esc Discard");
        }
        if (pending.valid() && pending.wait_for(0ms) == std::future_status::ready) {
            try { message = pending.get(); }
            catch (...) { message = "Plan failed. Check the workspace, file and trusted catalog."; }
        }
        Elements lines;
        std::istringstream input(message);
        for (std::string line; std::getline(input, line);) lines.push_back(paragraph(line));
        return Panel("Plan", "Infrastructure Boot",
            vbox({form->Render(), separatorLight(),
#ifdef __APPLE__
                  paragraph("Ubuntu 22.04 · Import a plan, review services and select Set up server.") | color(Accent),
#else
                  paragraph("Ubuntu 22.04 · Enter an absolute Plan file path before importing.") | color(Accent),
#endif
                  vbox(std::move(lines)) | flex}),
            "Tab Move    Esc Back    Setup asks before changing the server");
    });
    auto controls = CatchEvent(view, [&](Event event) {
        if (pending.valid()) return event != Event::Custom;
        if (!local()) { screen.Exit(); return true; }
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
        }
        if (event == Event::Escape) { screen.Exit(); return true; }
        return false;
    });
    while (local()) {
        requested.reset();
        {
            Repaint poll(screen);
            screen.Loop(controls);
        }
        if (!requested || !setup || !local()) return;
        // Leave the alternate screen and stop the input loop before handing
        // the terminal to the installer. Resume the same draft afterwards.
        switch (setup->RunOwnerAction(*requested, workspace, file)) {
            case Core::OwnerSetupResult::Completed:
                message = *requested == Core::OwnerAction::PrepareFiles
                    ? "Workspace ready. Complete owner.json, env/ and secrets/ before server setup."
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
            Maybe(Button(showDashboard ? "Network" : "Dashboard", open),
                  [&] { return showDashboard || authorized(); }),
            Button("Disconnect", [&] { disconnect = true; screen.Exit(); }),
            Button("Quit", [&] { quit = true; screen.Exit(); }),
        });
        auto page = Container::Vertical({body, controls});
        auto view = Renderer(page, [&] {
            if (showDashboard && !authorized()) return text("Access expired. Sign in again.");
            return Panel(showDashboard ? "Dashboard" : "Connect to network", "Mesh",
                vbox({paragraph(session.NetworkStatus()) | color(Accent), body->Render() | flex, controls->Render()}),
                "Tab Move    Enter Select    Esc Back");
        });
        Repaint poll(screen);
        screen.Loop(CatchEvent(view, [&](Event event) {
            if (showDashboard && !authorized()) { switchPage = true; screen.Exit(); return true; }
            if (event == Event::Escape) {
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

void ModuleDetails(const Core::ExtensionDescriptor& descriptor, IExtensionInterface& module,
                   bool mouse, const Allowed& local) {
    auto* cli = dynamic_cast<Core::IExtensionCliProvider*>(&module);
    int index = 0;
    std::string notice;
    while (local()) {
        auto& registry = Core::ExtensionRegistry::Instance();
        std::string state = "Loaded";
        for (const auto& status : registry.BuildExtensionStatusSnapshot()) {
            if (status.id == descriptor.id && !status.healthSummary.empty())
                state = status.healthStatus + " · " + status.healthSummary;
        }
        std::vector<Item> actions{{"status", "Refresh status", state}};
        if (cli) for (const auto& flag : cli->GetCliArgDescriptors()) {
            const bool bootstrap = descriptor.id == "dockerorchestrator" && flag.Flag == "docker-bootstrap";
            actions.push_back({bootstrap ? "bootstrap" : "reference",
                               bootstrap ? "Install Docker" : "--" + flag.Flag,
                               flag.Description + (bootstrap ? "" : "  Run this command through the local CLI.")});
        }
        actions.push_back({"back", "Back", "Close this extension."});
        const auto action = Pick(descriptor.name, "Managed", actions, mouse, index, notice);
        if (action == "back" || action.empty() || !local()) return;
        if (action == "bootstrap" && cli) {
            int confirm = 0;
            if (Pick("Install Docker", "Local host", {{"back", "Cancel", "Leave this host unchanged."},
                    {"install", "Install", "Run the restricted Docker bootstrap helper on this host."}},
                     mouse, confirm) == "install" && local()) {
                cli->ApplyCliArgs({{"docker-bootstrap", ""}});
                notice = "Docker bootstrap finished. Check the orchestrator log for the result.";
            }
        } else if (action == "reference") notice = "This operation requires the local CLI.";
        else notice.clear();
    }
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
        } else ModuleDetails(descriptor, *instance, prefs.mouse, local);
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
        const auto choice = Pick(home.Title, "Local", actions, prefs.mouse, cursor, notice);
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
