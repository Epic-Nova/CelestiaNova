#include "../Source/ClientMode.h"
#include <cassert>
#include <chrono>
#include <iostream>

namespace {
namespace fs = std::filesystem;
using namespace CanvasCore::Client;
using json = nlohmann::json;

template<typename F>
void rejected(F action) {
    try { action(); } catch (const std::exception&) { return; }
    throw std::logic_error("Expected rejection");
}

void checkModes() {
    for (const std::size_t count : {0, 1, 2, 64}) {
        assert(ResolveMode(false, false, false, count) ==
               (count == 0 ? Mode::Local : count == 1 ? Mode::Single : Mode::Multiple));
        assert(ResolveMode(true, false, true, count) == Mode::SignIn);
        assert(ResolveMode(true, false, false, count) == Mode::SignIn);
        for (const auto mesh : {false, true}) {
            assert(ResolveMode(mesh, true, false, count) == Mode::SignIn);
            assert(ResolveMode(mesh, true, true, count) == Mode::Network);
        }
    }
}

void checkCatalog(const fs::path& path) {
    const auto defaults = Core::LoadNetworkCatalog(path);
    assert(defaults.size() == 2);
    assert(KnownEndpoint(defaults, "epic-nova", "https://gateway.api.epicnova.net"));
    assert(KnownEndpoint(defaults, "local-dev", "https://localhost:8443"));
    assert(!KnownEndpoint(defaults, "local-dev", "https://gateway.api.epicnova.net"));

    const auto valid = json::parse(std::ifstream("Configs/networks.example.json"));
    std::ofstream(path) << valid;
    assert(KnownEndpoint(Core::LoadNetworkCatalog(path), "aurora", "https://gateway.aurora.example"));
    for (const auto& pair : std::vector<std::pair<std::string,std::string>>{
             {"id", "local-dev"}, {"party", "third"}, {"label", "Epic Nova"},
             {"label", "Unsafe\nName"}, {"gateway", "https://gateway.api.epicnova.net"},
             {"gateway", "https://127.0.0.1"}, {"gateway", "https://localhost"},
             {"gateway", "https://api.localhost"}, {"gateway", "https://gateway.example:0"},
             {"gateway", "https://api.example:65536"}, {"gateway", "http://api.example"},
             {"gateway", "https://api.example/api/"}, {"gateway", "https://api.example@other.example"},
             {"gateway", "https://api.example#foo"}, {"gateway", "https://api.example?xyz=true"}}) {
        auto invalid = valid;
        invalid["networks"][0][pair.first] = pair.second;
        std::ofstream(path) << invalid;
        rejected([&] { Core::LoadNetworkCatalog(path); });
    }
    auto local = valid;
    local["local_dev_gateway"] = "https://127.0.0.1:9443";
    std::ofstream(path) << local;
    assert(KnownEndpoint(Core::LoadNetworkCatalog(path), "local-dev", "https://127.0.0.1:9443"));
    local["local_dev_gateway"] = "https://localhost.other.example";
    std::ofstream(path) << local;
    rejected([&] { Core::LoadNetworkCatalog(path); });
}

void checkAssignments(const fs::path& path) {
    assert(Assignments({}, path).empty());
    assert(Assignments({"dockerorchestrator", "dockerorchestrator"}, path).size() == 1);
    const auto valid = json::parse(std::ifstream("Configs/responsibilities.example.json"));
    std::ofstream(path) << valid;
    const auto roles = Assignments({"dockerorchestrator", "novaapiservice"}, path);
    assert((roles == std::vector<std::string>{"dockerorchestrator", "stalwartorchestrator", "novaapiservice"}));
    rejected([&] { Assignments({"../../lib"}, path); });
    auto invalid = valid;
    invalid["extensions"].push_back("dockerorchestrator");
    std::ofstream(path) << invalid;
    rejected([&] { Assignments({}, path); });
}

void checkSchemas() {
    for (const auto* suffix : {".json", ".example.json"}) {
        const auto schema = json::parse(std::ifstream(
            std::string("Extensions/Core/CanvasCore/MenuDefinitions/CanvasCore_MenuDefinitions") + suffix));
        std::vector<std::string> main, options;
        for (const auto& menu : schema.at("menus")) {
            for (const auto& section : menu.at("sections")) for (const auto& field : section.at("fields")) {
                if (menu.at("id") == "main") main.push_back(field.at("defaultValue"));
                if (menu.at("id") == "options") {
                    options.push_back(field.at("id"));
                    assert(field.at("valueStorage") == "RuntimeOnly");
                }
            }
        }
        assert((main == std::vector<std::string>{"connect", "extensions", "plan", "options", "quit"}));
        assert((options == std::vector<std::string>{"rememberLogin","mouse","confirmLaunch"}));
    }
}
} // namespace

int main(int argc, char** argv) {
    const auto root = argc > 1 ? fs::path(argv[1]) : fs::temp_directory_path();
    const auto dir = root / ("celestia-modes-" + std::to_string(std::chrono::steady_clock::now().time_since_epoch().count()));
    if (!fs::create_directory(dir)) return 1;
    checkModes();
    checkCatalog(dir / "networks.json");
    checkAssignments(dir / "responsibilities.json");
    checkSchemas();
    fs::remove_all(dir);
    std::cout << "Client mode, assignment, network binding and menu tests passed.\n";
}
