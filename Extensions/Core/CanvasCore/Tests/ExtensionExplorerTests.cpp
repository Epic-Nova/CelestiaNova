#include "../Source/ExtensionExplorer.h"
#include <filesystem>
#include <fstream>
#include <iostream>
#include <set>
#include <stdexcept>

namespace {
namespace fs = std::filesystem;
using namespace CanvasCore;
using namespace CanvasCore::ExtensionExplorer;
using Json = nlohmann::json;

void Check(bool ok, const std::string& context) {
    if (!ok) throw std::runtime_error(context);
}
bool Has(const Rows& rows, const std::string& id) {
    return std::any_of(rows.begin(), rows.end(), [&](const auto& row) { return row.id == id; });
}

struct Module : IExtensionInterface {
    void StartupModule() override {}
    void ShutdownModule() override {}
};

struct Fixture : Module, Core::IExtensionCliProvider, ILocalManagementEditor {
    int edited = 0, installs = 0;
    std::vector<std::string> LocalEditTargets() const override { return {"alpha", "beta"}; }
    LocalEditResult EditLocal(const std::string& target, const LocalAccess& access) override {
        Check(access() && target == "beta", "wrong profile or access");
        ++edited;
        return {EditOutcome::Completed, "Saved."};
    }
    std::vector<Core::FExtensionCliArgDescriptor> GetCliArgDescriptors() const override {
        return {{"docker-bootstrap", "Fixed action", false}, {"edit", "Untrusted CLI name", false}};
    }
    void ApplyCliArgs(const std::vector<Core::FExtensionCliArg>& args) override {
        Check(args.size() == 1 && args[0].Flag == "docker-bootstrap" && args[0].Value.empty(), "CLI escape");
        ++installs;
    }
};

void Actions() {
    Fixture provider;
    bool local = true;
    const auto exercise = [&](const std::string& id, const std::vector<std::string>& choices, bool revoke = false) {
        Core::ExtensionDescriptor descriptor;
        descriptor.id = id;
        std::size_t step = 0;
        Explore(descriptor, provider, Json::object(), [&] { return local; },
            [&](const auto&, const auto&, const Rows& rows, int& cursor, const auto&) {
                Check(step < choices.size(), "unexpected menu");
                const auto& wanted = choices.at(step++);
                const auto row = std::find_if(rows.begin(), rows.end(), [&](const Row& option) {
                    return wanted == option.id || wanted == option.label;
                });
                Check(row != rows.end(), "missing choice " + wanted);
                cursor = static_cast<int>(row - rows.begin());
                if (revoke && step == choices.size()) local = false;
                return row->id;
            }, [](auto&) { throw std::runtime_error("unexpected plan"); });
        Check(step == choices.size(), "unvisited menu");
    };
    exercise("unrelated", {"commands", "--docker-bootstrap", "back", "back", "back"});
    exercise("dockerorchestrator", {"bootstrap", "back", "back"});
    Check(provider.installs == 0, "CLI help or cancel triggered an install");
    exercise("dockerorchestrator", {"bootstrap", "install", "back"});
    Check(provider.installs == 1, "fixed installer did not run");
    exercise("dockerorchestrator", {"bootstrap", "install"}, true);
    Check(provider.installs == 1, "installer survived loss of local mode");
    exercise("stalwartorchestrator", {});
    local = true;
    for (const auto& id : {"stalwartorchestrator", "corednsorchestrator", "novafleetregistryservice", "novapackageservice"}) {
        const auto before = provider.edited;
        exercise(id, {"edit", "beta", "back", "back"});
        Check(provider.edited == before, "cancel submitted a draft");
        exercise(id, {"edit", "beta", "open", "back"});
        Check(provider.edited == before + 1, "expected typed editor");
        exercise(id, {"edit", "beta", "open"}, true);
        Check(provider.edited == before + 1, "editor survived loss of local mode");
        local = true;
    }
    const auto rows = Parameters(Json::parse(R"({"parameterSchema":{"schema_version":1,
        "required":[{"key":"APP_KEY","secret":true,"default":"PRIVATE","description":"PRIVATE"}]}})"));
    Check(rows.size() == 1 && rows[0].detail.find("protected") != std::string::npos &&
          rows[0].detail.find("PRIVATE") == std::string::npos, "secret field leaked");
}

void Coverage(const fs::path& extensions) {
    std::set<std::string> ids;
    std::size_t native = 0, projected = 0, inputs = 0;
    for (const auto& entry : fs::recursive_directory_iterator(extensions)) {
        const auto path = entry.path();
        if (path.extension() != ".json" || path.stem() != path.parent_path().filename()) continue;
        const auto doc = Json::parse(std::ifstream(path));
        if (!doc.contains("id") || !doc.contains("targetName")) continue;
        const auto id = doc.at("id").get<std::string>();
        Check(ids.insert(id).second, "duplicate module " + id);
        if (doc.contains("canvas") && doc.at("canvas").contains("menuDefinitions")) {
            const auto& menu = doc.at("canvas").at("menuDefinitions");
            const auto data = Json::parse(std::ifstream(path.parent_path() / menu.at("file").get<std::string>()));
            Check(data.at("schema") == "canvas.menu.definitions.v1" && data.at("schema") == menu.at("schema")
                  && data.at("ownerExtensionId") == id && !data.at("menus").empty(), "invalid native menu " + id);
            ++native;
            continue;
        }
        // Exercise the minimum view available even if a platform variant
        // does not expose optional providers. Do not start module processes.
        Core::ExtensionDescriptor descriptor;
        descriptor.id = id;
        descriptor.name = doc.at("name");
        descriptor.description = doc.value("description", "");
        Module module;
        bool visited = false;
        Explore(descriptor, module, doc, [] { return true; },
            [&](const std::string& title, const auto&, const Rows& rows, int&, const auto&) {
                Check(!visited && title == descriptor.name && Has(rows, "status") && Has(rows, "links")
                      && Has(rows, "about") && Has(rows, "back") && !Has(rows, "edit") && !Has(rows, "bootstrap"), id);
                if (doc.contains("parameterSchema")) {
                    const auto& schema = doc.at("parameterSchema");
                    const auto count = schema.value("required", Json::array()).size() +
                                       schema.value("optional", Json::array()).size();
                    Check(Parameters(doc).size() == count && Has(rows, "inputs") == (count > 0), "input coverage " + id);
                    inputs += count;
                }
                visited = true;
                return "back";
            }, [](auto&) { throw std::runtime_error("unexpected launch"); });
        Check(visited, "missing projection " + id);
        ++projected;
    }
    Check(ids.size() >= 55 && native && projected, "incomplete source tree");
    std::cout << ids.size() << " extensions, " << native << " declared menus, " << projected
              << " provider views, " << inputs << " configuration fields\n";
}
}

int main(int argc, char** argv) try {
    Actions();
    Coverage(argc > 1 ? argv[1] : "Extensions");
    return 0;
} catch (const std::exception& error) {
    std::cerr << "Extension explorer test failed. " << error.what() << '\n';
    return 1;
}
