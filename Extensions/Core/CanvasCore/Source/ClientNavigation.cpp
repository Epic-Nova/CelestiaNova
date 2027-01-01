#include "CanvasCore.h"
#include "Utils/CanvasTerminal.h"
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
#include "NetworkDirectory.h"
#include "ServicePlan.h"

#include <algorithm>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <future>
#include <map>
#include <iostream>
#include <optional>

namespace {
using namespace CanvasCore::Client;
using namespace std::chrono_literals;
namespace fs = std::filesystem;
using Definition = CanvasCore::MenuSchema::FCanvasMenuDefinition;
using Json = nlohmann::json;

struct Item {
    std::string id, label, detail;
};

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
        const auto timeout = std::chrono::steady_clock::now() + 6s;
        const auto result = Core::RunCanvas(
            {{"kind", "message"}, {"title", "Connect to network"}, {"subtitle", "Directory"},
             {"notice", "Checking signed network list\n" + origin}, {"mouse", mouse}},
            [&](const Json&) -> Json {
                if (future.wait_for(0ms) == std::future_status::ready) return {{"exit", "ready"}};
                if (std::chrono::steady_clock::now() >= timeout) return {{"exit", "timeout"}};
                return Json::object();
            });
        if (result.value("id", "") == "timeout") return "Directory timed out.";
        if (result.value("id", "") != "ready") return "Refresh cancelled.";
        const auto response = future.get();
        if (!response.transportSucceeded || response.statusCode != 200)
            return "Directory unavailable. Only valid entries are shown.";
        const auto revision = UpdateDirectory(response.body, origin);
        return "Verified directory revision " + std::to_string(revision) + ".";
    } catch (const std::exception&) {
        return "Refresh failed. Check signature, validity, revision and cache access.";
    }
}

std::string Pick(const std::string& title, const std::string& mode, const std::vector<Item>& items,
                 bool mouse, int& cursor, const std::string& notice = {}, const std::string& stats = {}) {
    if (items.empty()) return {};
    cursor = std::clamp(cursor, 0, static_cast<int>(items.size()) - 1);
    const bool home = mode == "Local" && items.front().id == "connect";
    Json model{{"kind", home ? "home" : "menu"}, {"title", title}, {"subtitle", mode},
               {"mouse", mouse}, {"index", cursor}, {"notice", notice}, {"stats", stats}};
    for (const auto& item : items) {
        model["items"].push_back({{"id", item.id}, {"label", item.label}, {"description", item.detail}});
    }
    if (Core::CanvasGerman()) {
        model["language"] = "de";
        if (mode == "Local") model["subtitle"] = "Lokal";
        if (mode == "Device") model["subtitle"] = "Gerät";
        if (home) model["title"] = "Lokaler Arbeitsbereich";
        if (title == "Options") model["title"] = "Optionen";
        if (title == "Connect to network") model["title"] = "Netzwerk verbinden";
        if (title == "Extensions") model["title"] = "Erweiterungen";
        const std::map<std::string, std::pair<std::string, std::string>> labels{
            {"connect", {"Netzwerk verbinden", "Gateway auswählen und mit Nova ID anmelden."}},
            {"extensions", {"Erweiterungen", "Lokale Erweiterungen und ihre Funktionen ansehen."}},
            {"plan", {"Plan", "Infrastruktur importieren, Dienste bearbeiten und Ubuntu einrichten."}},
            {"options", {"Optionen", "Sprache, Anmeldung und Bedienung einstellen."}},
            {"quit", {"Beenden", "Celestia Nova schließen."}},
            {"rememberLogin", {"Anmeldung merken", "KeyForge speichert die Sitzung auf diesem Gerät."}},
            {"mouse", {"Maussteuerung", "Details bei Mausbewegung anzeigen und per Klick auswählen."}},
            {"confirmLaunch", {"Start bestätigen", "Vor dem Laden einer Erweiterung nachfragen."}},
            {"back", {"Zurück", "Zum vorherigen Menü."}}
        };
        if (home || title == "Options" || title == "Connect to network") for (auto& row : model["items"]) {
            auto it = labels.find(row.at("id").get<std::string>());
            if (it == labels.end()) continue;
            const auto label = row.at("label").get<std::string>();
            row["label"] = (label.rfind("[", 0) == 0 ? label.substr(0,4) : "") + it->second.first;
            row["description"] = it->second.second;
        }
    }
    const auto result = Core::RunCanvas(model);
    const auto index = result.value("index", cursor);
    if (index < 0 || static_cast<std::size_t>(index) >= items.size()) return {};
    cursor = index;
    // Some read-only catalogs use the same action for multiple rows.
    const auto id = result.value("id", "");
    return id != "esc" && id == items[cursor].id ? id : std::string{};
}

struct Preferences {
    bool mouse = true;
    bool confirmLaunch = true;
    std::string language = "en";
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
        const auto lang = options.value("language", "en");
        if (lang != "en" && lang != "de") throw std::invalid_argument("Invalid language");
        language = lang;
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
            const auto data = nlohmann::json{{"mouse", mouse}, {"confirmLaunch", confirmLaunch}, {"language", language}}.dump(2) + "\n";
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
            if (field.Id == "language") {
                settings.push_back({"language", prefs.language == "de" ? "Sprache   ‹ Deutsch ›" : "Language   ‹ English ›",
                    prefs.language == "de" ? "Auf diesem Gerät zu Englisch wechseln." : field.Description});
                continue;
            }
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
            if (choice == "language") next.language = prefs.language == "de" ? "en" : "de";
            if (next.Save()) {
                prefs = next;
                Core::SetCanvasGerman(prefs.language == "de");
            }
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

Json Input(const std::string& id, const std::string& label, const std::string& value,
           const std::string& placeholder) {
    return {{"type", "input"}, {"id", id}, {"label", label}, {"value", value},
            {"placeholder", placeholder}};
}

// A session holds the draft and planner capabilities on the host. Ratatui
// receives only menu data and field values, never the setup or SSH context.
class PlanSession {
public:
    PlanSession(Core::IInfrastructurePlanner& planner, bool mouse, const Allowed& local)
        : planner_(planner), setup_(dynamic_cast<Core::IOwnerServerSetup*>(&planner)),
          mouse_(mouse), local_(local) {
        if (const auto* configured = std::getenv("INFRA_CELESTIA_WORKSPACE")) workspace_ = configured;
        if (workspace_.empty()) return;
        std::error_code ec;
        const auto saved = fs::u8path(workspace_) / "owner.infraboot";
        if (fs::is_regular_file(fs::symlink_status(saved, ec))) {
            file_ = saved.string();
            selectedDraft_ = file_;
            catalog_ = "owner";
            notice_ = "Existing owner draft selected. Use Edit services to continue.";
        }
    }

    void Run() {
        while (local_()) {
            if (showMap_) {
                if (!Map()) return;
                continue;
            }
            const auto response = Ask(Controls());
            const auto id = response.value("id", "");
            if (!local_() || id.empty() || id == "esc" || id == "back") return;
            index_ = response.value("index", index_);
            const auto& fields = response.at("values");
            workspace_ = fields.at("workspace").get<std::string>();
            file_ = fields.at("file").get<std::string>();
            catalog_ = fields.at("catalog").get<std::string>();
            offerings_ = fields.at("offerings").get<std::string>();
            if (id == "f2") showMap_ = true;
            else if (id == "create" || id == "validate") Submit(id == "create");
            else if (id == "edit") Edit({});
            else if (id == "import") Import(false);
#ifndef _WIN32
            else if (id == "f3") Setup(Core::OwnerAction::PinGit);
            else if (id == "prepare") Setup(Core::OwnerAction::PrepareFiles);
            else if (id == "setup") Setup(Core::OwnerAction::SetupServer);
            else if (id == "update") Setup(Core::OwnerAction::ApplyUpdate);
#endif
            else return;
        }
    }

private:
    Core::IInfrastructurePlanner& planner_;
    Core::IOwnerServerSetup* const setup_;
    const bool mouse_;
    const Allowed& local_;
    std::string workspace_, file_, selectedDraft_, catalog_ = "local", offerings_, notice_, node_;
    int index_ = 0;
    bool showMap_ = true;

    Json Ask(Json model, const Core::CanvasTick& onTick = {}) const {
        if (Core::CanvasGerman()) {
            model["language"] = "de";
            const std::map<std::string, std::string> labels{
                {"Workspace","Arbeitsordner"},{"Plan file","Plandatei"},{"Trusted catalog","Vertrauenswürdiger Katalog"},
                {"Offerings for a new plan","Angebote für neuen Plan"},{"Create new plan","Plan erstellen"},
                {"Validate plan","Plan prüfen"},{"Edit services","Dienste bearbeiten"},{"Import .infraboot",".infraboot importieren"},
                {"Prepare files","Dateien vorbereiten"},{"Set up server","Server einrichten"},
                {"Apply update","Update anwenden"},{"Back","Zurück"},
                {"Save draft","Entwurf speichern"},{"Discard","Verwerfen"},{"Enabled","Aktiv"},{"Service","Dienst"},
                {"CPU shares","CPU-Anteile"},{"Restart policy","Neustartregel"},
                {"Configuration depth","Konfigurationstiefe"},{"Assign existing key","Vorhandenen Schlüssel zuweisen"},
                {"Create if missing","Falls nötig neu erstellen"},{"Remove assignment","Zuweisung entfernen"},
                {"Environment file","Umgebungsdatei"},{"Build context","Build-Kontext"},{"Container port","Container-Port"}
            };
            auto translate = [&](Json& text) {
                if (text.is_string()) {
                    auto found = labels.find(text.get<std::string>());
                    if (found != labels.end()) text = found->second;
                }
            };
            translate(model["title"]);
            if (model.contains("items")) for (auto& row : model["items"]) translate(row["label"]);
        }
        return Core::RunCanvas(model, [&](const Json& event) -> Json {
            if (!local_()) return {{"exit", "esc"}};
            return onTick ? onTick(event) : Json::object();
        });
    }

    bool Map() {
        Utils::Topology::Model topology;
        try {
            topology = LoadPlanTopology(file_, file_.empty());
        } catch (const std::exception&) {
            showMap_ = false;
            notice_ = file_.empty() ? "Example unavailable. Import a plan or create one here." :
                "Map unavailable. Import a supported plan into your private workspace, then press F2.";
            return true;
        }
        auto model = Core::CanvasGraph(topology);
        model["mouse"] = mouse_;
        model["notice"] = notice_;
        model["selected"] = node_;
        const auto response = Ask(model);
        const auto id = response.value("id", "");
        if (!local_() || id == "esc" || id.empty()) return false;
        node_ = response.value("selected", "");
        if (id == "f2") showMap_ = false;
        else if (id == "open") {
            // Validate the action against the snapshot, including read-only nodes.
            const auto node = std::find_if(topology.nodes.begin(), topology.nodes.end(),
                [&](const auto& row) { return row.id == node_; });
            if (node == topology.nodes.end()) return false;
            if (node->action == "Import example" && file_.empty()) Import(true);
            else if (node->action == "Edit service" && !file_.empty()) Edit(node_);
        } else if (id != "refresh") return false;
        return true;
    }

    Json Controls() const {
        Json fields = Json::array({
            Input("workspace", "Workspace", workspace_, "Absolute directory"),
            Input("file", "Plan file", file_, "Absolute .infraboot path"),
            Input("catalog", "Trusted catalog", catalog_, "local, owner or trusted HTTPS origin"),
            Input("offerings", "Offerings for a new plan", offerings_, "Leave blank for owner. Local example: cdn,storage-api"),
            {{"id", "create"}, {"label", "Create new plan"}},
            {{"id", "validate"}, {"label", "Validate plan"}},
            {{"id", "edit"}, {"label", "Edit services"}},
            {{"id", "import"}, {"label", "Import .infraboot"}},
#ifndef _WIN32
            {{"id", "prepare"}, {"label", "Prepare files"}},
            {{"id", "setup"}, {"label", "Set up server"}},
            {{"id", "update"}, {"label", "Apply update"}},
#endif
            {{"id", "back"}, {"label", "Back"}}
        });
        Json keys = Json::array({"f2"});
        Json labels{{"f2", "Service map"}};
#ifndef _WIN32
        keys.push_back("f3");
        labels["f3"] = "Pin Git";
#endif
        const std::string help =
            "Service map\nF2 opens the selected plan. The bundled Ubuntu example stays read-only until Import example.\n\n"
            "Your workspace\nChoose an absolute folder you own with mode 0700. Import .infraboot copies the plan into a private draft.\n\n"
            "Edit services\nSupply the Git source and pinned revision, then review the build, domain and environment path.\n\n"
            "Pin Git\nSave the draft, then use F3 in Controls. GitHub tree URLs select a subfolder. Existing commits stay pinned.\n\n"
            "Setup\nPrepare files creates local templates. Set up server asks for confirmation before contacting the host.\n\n"
            "Apply update\nChoose a .cnupdate package for the selected workspace. No plan import is required.";
#ifdef __APPLE__
        const auto prompt = "Ubuntu 22.04 · Enter an absolute path or choose a file on import.";
#else
        const auto prompt = "Ubuntu 22.04 · Enter an absolute Plan file path before importing.";
#endif
        return {{"kind", "form"}, {"title", "Plan"}, {"subtitle", "Infrastructure Boot"}, {"mouse", mouse_},
                {"index", index_}, {"notice", notice_.empty() ? prompt : notice_}, {"help", help},
                {"keys", std::move(keys)}, {"keyLabels", std::move(labels)}, {"items", std::move(fields)}};
    }

    void Submit(bool create) {
        auto done = std::async(std::launch::async, [this, create] {
            return create ? planner_.CreateInfrastructurePlan(workspace_, file_, catalog_, offerings_)
                          : planner_.PreviewInfrastructurePlan(workspace_, file_, catalog_);
        });
        // Do not return to editable fields while the provider still uses them.
        Core::RunCanvas({{"kind", "message"}, {"title", "Plan"}, {"mouse", mouse_},
                         {"notice", create ? "Creating the plan…" : "Validating the plan…"}},
                        [&](const Json&) -> Json {
                            if (done.wait_for(0ms) == std::future_status::ready) return {{"exit", "ready"}};
                            return Json::object();
                        });
        try { notice_ = done.get(); }
        catch (...) { notice_ = "Plan failed. Check the workspace, file and trusted catalog."; }
    }

    void Import(bool example) {
        try {
            const auto chosen = example ? PlanExamplePath() : ChoosePlan(file_, selectedDraft_);
            if (chosen.empty()) {
                notice_ = "No file selected. Your draft is unchanged.";
                return;
            }
            if (!local_()) return;
            file_ = OwnerPlan::ImportOwnerPlan(workspace_, chosen);
            selectedDraft_ = file_;
            catalog_ = "owner";
            offerings_.clear();
            const auto missing = OwnerPlan::Draft(fs::u8path(file_)).Incomplete();
            notice_ = "Plan imported. " + std::to_string(missing) +
                      " incomplete services. Use Edit services to review your copy.";
        } catch (const std::exception&) {
            showMap_ = false;
            notice_ = "Import failed. Check the owner plan and private workspace (0700). Use a new folder for a different draft.";
        }
    }

    static void UpdateService(OwnerPlan::Service& row, const Json& values) {
        const auto label = values.at("configuration_depth").get<std::string>();
        const auto depth = std::find_if(OwnerPlan::Depths.begin(), OwnerPlan::Depths.end(),
                [&](const auto& d) { return OwnerPlan::DepthLabel(d) == label; });
        OwnerPlan::Check(depth != OwnerPlan::Depths.end());
        const bool changed = row.depth != *depth;
        row.depth = *depth;
        if (values.contains("cpu_shares")) row.cpuShares = values.at("cpu_shares").get<std::string>();
        if (values.contains("restart")) {
            row.restart = values.at("restart").get<std::string>();
            if (row.restart == "Default") row.restart.clear();
        }
        if (!row.source) return;
        const auto enabled = values.at("enabled").get<std::string>();
        OwnerPlan::Check(enabled == "true" || enabled == "false");
        row.enabled = enabled == "true";
        for (std::size_t n = 0; n < OwnerPlan::Fields.size(); ++n)
            if (values.contains(OwnerPlan::Fields[n].key))
                row.values[n] = values.at(OwnerPlan::Fields[n].key).get<std::string>();
        if (changed) row.FillDefaults();
    }

    static std::string ServiceSummary(const OwnerPlan::Service& row) {
        const auto missing = row.Missing();
        if (!row.source) {
            auto summary = row.id + "  /  " + OwnerPlan::DepthLabel(row.depth) + "\n" + row.install + " · " + row.target;
            if (!missing.empty()) return summary + "\nMissing " + missing;
            if (row.containerSettings) {
                const auto runtime = row.Profile().at("runtime");
                summary += "\nCPU shares · " + (row.cpuShares.empty() ? runtime.at("cpu_shares").dump() : row.cpuShares)
                        + "\nRestart · " + (row.restart.empty() ? runtime.at("restart").get<std::string>() : row.restart);
            }
            return summary + "\nPlacement is fixed by the catalog.";
        }
        const auto status = !row.enabled ? "Disabled" :
            missing.empty() ? "All fields entered" : "Missing " + missing;
        const auto& recipe = row.values[3];
        const std::string expected = recipe == "@celestia/laravel" || recipe == "@celestia/auth" ? "8080" :
            recipe == "@celestia/astro" || recipe == "@celestia/portal" ? "4321" : "";
        if (row.enabled && !expected.empty() && row.values[6] != expected)
            return row.id + "  /  Check container port\nUse " + expected + " for " + recipe +
                   ". Each container has its own network namespace. The internal port can be reused.";
        const auto guidance = row.values[0].find("/tree/") != std::string::npos
            ? "Clear Commit, save, then use F3 Pin Git to import the folder and revision."
            : "Build in the selected folder. Environment files stay outside Git. F3 pins saved sources in Controls.";
        return row.id + "  /  " + status + "\n" + guidance;
    }

    void KeyForge(OwnerPlan::Service& row) const {
        const auto response = Ask({
            {"kind", "form"}, {"title", "KeyForge · APP_KEY"}, {"subtitle", row.KeyReference()}, {"mouse", mouse_},
            {"notice", Core::CanvasGerman()
                ? "Nur die Referenz wird gespeichert. Beim Setup bleibt ein vorhandener Schlüssel erhalten. Bei einem Konflikt bricht die Einrichtung ab."
                : "Only the reference is saved. Setup keeps existing keys and stops on a conflict. Creation runs on the server during setup."},
            {"items", Json::array({
                {{"id", "existing"}, {"label", "Assign existing key"}},
                {{"id", "create"}, {"label", "Create if missing"}},
                {{"id", "clear"}, {"label", "Remove assignment"}},
                {{"id", "back"}, {"label", "Back"}}
            })}
        });
        const auto action = response.value("id", "");
        if (action == "existing" || action == "create") row.keyPolicy = action;
        if (action == "clear") row.keyPolicy.clear();
    }

    void Edit(const std::string& selected) {
        if ((catalog_ != "owner" && catalog_ != "local") || file_.empty()) {
            showMap_ = false;
            notice_ = "Use trusted catalog owner or local and an absolute .infraboot path. Create the plan first.";
            return;
        }
        try {
            if (catalog_ == "local") LoadPlanTopology(file_, false);
            OwnerPlan::Draft draft(fs::u8path(file_), catalog_ == "local");
            auto& services = draft.services;
            auto current = std::find_if(services.begin(), services.end(),
                [&](const auto& entry) { return entry.id == selected; });
            if (selected.empty()) current = services.begin();
            OwnerPlan::Check(current != services.end());
            std::vector<std::string> ids;
            for (const auto& service : services) ids.push_back(service.id);
            std::vector<std::string> depths;
            for (const auto& depth : OwnerPlan::Depths) depths.push_back(OwnerPlan::DepthLabel(depth));
            int focus = 0;
            std::string error;
            while (local_()) {
                Json fields = Json::array({
                    {{"type", "select"}, {"id", "service"}, {"label", "Service"}, {"notify", true},
                     {"value", current->id}, {"options", ids}},
                    {{"type", "select"}, {"id", "configuration_depth"}, {"label", "Configuration depth"}, {"notify", true},
                     {"value", OwnerPlan::DepthLabel(current->depth)}, {"options", depths},
                     {"description", Core::CanvasGerman()
                        ? "Auto ergänzt Katalogwerte. Minimal zeigt notwendige Angaben, Normal und Intermediate weitere Felder. Advanced zeigt alle Einstellungen."
                        : "Auto fills catalog defaults. Minimal shows required fields, Normal and Intermediate reveal more. Advanced shows all settings."}}
                });
                if (current->source) fields.push_back({{"type", "toggle"}, {"id", "enabled"}, {"label", "Enabled"},
                     {"notify", true}, {"value", current->enabled ? "true" : "false"}});
                for (std::size_t n = 0; current->source && n < OwnerPlan::Fields.size(); ++n) {
                    const auto& spec = OwnerPlan::Fields[n];
                    const auto preset = current->Default(spec.key);
                    if (current->depth != "auto" && !preset.empty() && preset == current->values[n]) continue;
                    auto input = Input(spec.key, spec.label, current->values[n], spec.hint);
                    input["group"] = n < 2 ? "Git" : n < 4 ? "Build" : n < 5 ? "Runtime" : "Network";
                    input["description"] = preset.empty() ? spec.hint : "Default · " + preset;
                    fields.push_back(std::move(input));
                }
                if (current->containerSettings) {
                    const auto runtime = current->Profile().at("runtime");
                    const bool advanced = current->depth == "advanced" || current->depth == "intermediate";
                    if (advanced || current->depth == "normal" || !current->cpuShares.empty() || current->Required("cpu_shares")) {
                        auto input = Input("cpu_shares", "CPU shares", current->cpuShares,
                            current->Required("cpu_shares") ? "Required" : "Default · " + runtime.at("cpu_shares").dump());
                        input["group"] = "Runtime";
                        input["description"] = "Relative CPU weight · 128–8192";
                        fields.push_back(std::move(input));
                    }
                    if (advanced || !current->restart.empty() || current->Required("restart"))
                        fields.push_back({{"type", "select"}, {"id", "restart"}, {"label", "Restart policy"},
                            {"value", current->restart.empty() ? "Default" : current->restart},
                            {"options", Json::array({"Default", "unless-stopped", "always"})},
                            {"description", "Default · " + runtime.at("restart").get<std::string>()}});
                }
                if ((current->depth == "advanced" && current->Laravel()) || !current->keyPolicy.empty()) {
                    fields.push_back({{"id", "keyforge"}, {"label", "APP_KEY · KeyForge"},
                        {"description", current->keyPolicy.empty() ? "Select a KeyForge reference" :
                           current->KeyReference() + (current->keyPolicy == "create" ? " · Create if missing" : " · Existing")}});
                }
                fields.push_back({{"id", "save"}, {"label", "Save draft"}});
                fields.push_back({{"id", "discard"}, {"label", "Discard"}});
                const auto response = Ask({
                    {"kind", "form"}, {"title", "Edit services"}, {"subtitle", catalog_ + "   /   " + current->id}, {"layout", current->source ? "service" : "form"},
                    {"index", focus}, {"mouse", mouse_}, {"items", std::move(fields)},
                    {"notice", error + ServiceSummary(*current)},
                    {"help", "Select a service with the arrow keys. Enter moves to its settings. "
                             "Tab moves between fields. Save draft writes all edits. Esc discards them."}
                }, [&](const Json& event) -> Json {
                    auto preview = *current;
                    UpdateService(preview, event.at("values"));
                    return {{"notice", error + ServiceSummary(preview)}};
                });
                const auto action = response.value("id", "");
                if (!local_() || action == "discard" || action == "esc" || action.empty()) {
                    notice_ = "Draft discarded. File unchanged.";
                    return;
                }

                // A selection change still carries the old service's input values.
                // Keep those edits in memory until the user explicitly saves.
                const auto& values = response.at("values");
                UpdateService(*current, values);
                focus = response.value("index", 0);
                if (action == "service") {
                    current = std::find_if(services.begin(), services.end(),
                        [&](const auto& row) { return row.id == values.at("service"); });
                    OwnerPlan::Check(current != services.end());
                } else if (action == "keyforge") {
                    KeyForge(*current);
                } else if (action == "save") {
                    try {
                        const bool normalized = draft.Save();
                        notice_ = std::string(normalized ? "Draft saved. Review normalized Git and domain fields. " : "Draft saved. ") +
                                  "Incomplete services " + std::to_string(draft.Incomplete()) +
                                  ". Select Validate plan to check the catalog and dependencies.";
                        return;
                    } catch (const std::exception&) {
                        error = "Save failed. Check CPU shares (128–8192), service settings, permissions and external edits.\n";
                    }
                } else OwnerPlan::Check(action == "enabled" || action == "configuration_depth");
            }
        } catch (const std::exception&) {
            showMap_ = false;
            notice_ = "Cannot edit this file. Select a plan in your own folder with no symbolic links (chmod 600).";
        }
    }

#ifndef _WIN32
    void Setup(Core::OwnerAction action) {
        const bool update = action == Core::OwnerAction::ApplyUpdate;
        if (!setup_ || (!update && (catalog_ != "owner" || file_.empty()))) {
            notice_ = "Import an Ubuntu owner plan before setup. A compatible CoreOrchestrator is required.";
            return;
        }
        try {
            workspace_ = OwnerPlan::SetupWorkspace(workspace_);
        } catch (const std::exception&) {
            notice_ = "Choose your own private workspace (0700), without symbolic links.";
            return;
        }
        if (update) {
            if (!local_()) return;
            // The updater owns the package chooser. No value from the open
            // plan or its catalogue becomes an update path or command.
            const bool german = Core::CanvasGerman();
            switch (setup_->RunOwnerAction(action, workspace_, {})) {
                case Core::OwnerSetupResult::Completed:
                    notice_ = german ? "Update abgeschlossen." : "Update completed.";
                    break;
                case Core::OwnerSetupResult::Cancelled:
                    notice_ = german ? "Update abgebrochen." : "Update cancelled.";
                    break;
                default:
                    notice_ = german ? "Update gestoppt. Prüfe den Hinweis im Assistenten."
                                     : "Update stopped. Check the update wizard for details.";
                    break;
            }
            return;
        }
        try {
            const OwnerPlan::Draft checked(fs::u8path(file_));
            if (action == Core::OwnerAction::SetupServer) {
                for (const auto& service : checked.services) {
                    const auto missing = service.Missing();
                    if (missing.empty()) continue;
                    notice_ = "Setup paused. " + service.id + " / Missing " + missing +
                              ". Edit services or disable unused apps. F3 pins Git commits.";
                    return;
                }
            }
        } catch (const std::exception&) {
            notice_ = "Check your private .infraboot file and import it again if needed.";
            return;
        }
        if (!local_()) return;
        // RunCanvas has relinquished the terminal. The installer prompts for
        // confirmation directly, without passing any credentials through a view.
        switch (setup_->RunOwnerAction(action, workspace_, file_)) {
            case Core::OwnerSetupResult::Completed:
                notice_ = action == Core::OwnerAction::PrepareFiles
                    ? "Workspace ready. Complete owner.json, env/ and secrets/ before server setup."
                    : action == Core::OwnerAction::PinGit
                    ? "Git review complete. Check the commits and build folders in Edit services."
                    : "Server setup complete. Keep your WireGuard profile private.";
                break;
            case Core::OwnerSetupResult::Cancelled:
                notice_ = "Setup cancelled. Your draft is still available.";
                break;
            default:
                notice_ = "Setup stopped. Check the wizard or MAC-SETUP.md before retrying.";
                break;
        }
    }
#endif
};

void Plan(Core::IInfrastructurePlanner& planner, bool mouse, const Allowed& local) {
    PlanSession(planner, mouse, local).Run();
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
    Core::SetCanvasGerman(prefs.language == "de");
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
            bool quit = false;
            if (!provider->RunCanvasMenuBody("aegis_login", prefs.mouse, &quit)) session->DisconnectNetwork();
            if (quit) return true;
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
        const auto stats = std::to_string(registry.ListExtensionDescriptors().size()) +
            (Core::CanvasGerman() ? " Erweiterungen   ·   " : " extensions   ·   ") +
            std::to_string(networks.size()) + (Core::CanvasGerman() ? (networks.size() == 1 ? " Netzwerk" : " Netzwerke") :
            (networks.size() == 1 ? " network" : " networks"));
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
