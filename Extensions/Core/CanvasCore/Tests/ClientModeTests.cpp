#include "../Source/HostAssignments.h"
#include "../Source/NetworkDirectory.h"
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
             {"gateway", "https://gateway.api.epicnova.net:443"}, {"gateway", "https://127.0.0.1"}, {"gateway", "https://localhost"},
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

void checkDirectory(const fs::path& dir, const fs::path& first, const fs::path& second,
                    const fs::path& reissue, const fs::path& pin) {
    namespace Dir = Core::NetworkDirectory;
    fs::create_directories(dir / "Configs");
    const auto path = dir / "Configs/networks.json";
    const auto anchor = json::parse(std::ifstream(pin));
    const auto origin = anchor.at("origin").get<std::string>();
    const auto older = json::parse(std::ifstream(first));
    const auto newer = json::parse(std::ifstream(second));
    const auto sameRevision = json::parse(std::ifstream(reissue));
    const auto now = Dir::Now();
    const auto expires = json::parse(newer.at("payload").get<std::string>()).at("expires_at").get<std::int64_t>();
    std::ofstream(Dir::PinPath(path)) << anchor;
    assert(Core::LoadNetworkCatalog(path).size() == 2);
    assert(UpdateDirectory(older.dump(), origin, path) == 1);
    assert(UpdateDirectory(newer.dump(), origin, path) == 2);
    assert(UpdateDirectory(newer.dump(), origin, path) == 2);
    assert(KnownEndpoint(Core::LoadNetworkCatalog(path), "aurora", "https://gateway.aurora.example"));
    rejected([&] { UpdateDirectory(sameRevision.dump(), origin, path); });
    rejected([&] { UpdateDirectory(older.dump(), origin, path); });
    rejected([&] { UpdateDirectory(newer.dump(), "https://other.example", path); });
    rejected([&] { UpdateDirectory(newer.dump(), origin, path, expires); });
    rejected([&] { UpdateDirectory(newer.dump(), origin, path, now - 60); });
    rejected([&] { Dir::Parse(R"({"id":1,"\u0069d":2})"); });
    rejected([&] { Dir::Parse(std::string(65537, 'x')); });
    auto tampered = newer;
    tampered["payload"] = tampered["payload"].get<std::string>() + " ";
    rejected([&] { UpdateDirectory(tampered.dump(), origin, path); });
    assert(Core::LoadNetworkCatalog(path).size() == 3);
    std::ofstream(Dir::CachePath(path)) << tampered;
    assert(Core::LoadNetworkCatalog(path).size() == 2);
    std::ofstream(Dir::CachePath(path)) << newer;
    auto wrong = anchor;
    wrong["origin"] = "https://other.example";
    std::ofstream(Dir::PinPath(path)) << wrong;
    assert(Core::LoadNetworkCatalog(path).size() == 2);
    wrong = anchor;
    wrong["minimum_revision"] = 3;
    std::ofstream(Dir::PinPath(path)) << wrong;
    assert(Core::LoadNetworkCatalog(path).size() == 2);
    std::ofstream(Dir::PinPath(path)) << anchor;
    fs::copy_file("Configs/networks.example.json", path);
    rejected([&] { UpdateDirectory(newer.dump(), origin, path); });
    assert(Core::LoadNetworkCatalog(path).size() == 3);
    std::cout << "Signed catalogue, expiry, trust pin, replay, collision and tamper tests passed.\n";
}

void checkDiscovery(const fs::path& dir) {
    fs::create_directories(dir / "journal");
    std::vector<std::string> roles;
    const auto uid = std::string(32, 'f');
    const auto instance = dir / "instances" / uid;
    const auto profile = instance / "share/celestianova/shipping-extensions.json";
    fs::create_directories(profile.parent_path());
    const json manifest{{"schema_version",1}, {"extensions",{"dockerorchestrator","canvascore"}},
                        {"requested",{"dockerorchestrator"}}};
    std::ofstream(profile) << manifest;
    const auto journal = dir / "journal/docker.json";
    json state{{"active",{{"id",uid},{"extensions",manifest["extensions"]}}},
               {"pending",{{"id","not-active"}}}};
    std::ofstream(journal) << state;
    Discovery::Fleet(roles, dir);
    Discovery::Shipping(roles, instance);
    assert((roles == std::vector<std::string>{"dockerorchestrator"}));
    roles.clear();
    state["retired"] = true;
    std::ofstream(journal) << state;
    Discovery::Fleet(roles, dir);
    assert(roles.empty());
    state["retired"] = false;
    state["active"]["extensions"] = {"other"};
    std::ofstream(journal) << state;
    rejected([&] { Discovery::Fleet(roles, dir); });
    state["active"]["id"] = "../role";
    std::ofstream(journal) << state;
    rejected([&] { Discovery::Fleet(roles, dir); });

    const auto status = dir / "service-status.json";
    json data = json::parse(R"({"managed":{"schema_version":1,"running":true,"captured_at":20,
        "expires_at":40,"requested":["novaapiservice"]},"extensions":[
        {"id":"novaapiservice","loaded":true},{"id":"signalcore","loaded":true}]})");
    std::ofstream(status) << data;
    Discovery::Service(roles, status, 40);
    assert(roles.empty());
    Discovery::Service(roles, status, 29);
    assert((roles == std::vector<std::string>{"novaapiservice"}));
    roles.clear();
    data["managed"]["running"] = false;
    std::ofstream(status) << data;
    Discovery::Service(roles, status, 30);
    assert(roles.empty());
    data["managed"]["running"] = true;
    data["extensions"][0]["loaded"] = false;
    std::ofstream(status) << data;
    rejected([&] { Discovery::Service(roles, status, 30); });
#ifndef _WIN32
    fs::create_symlink(status, dir / "spoof.json");
    rejected([&] { Discovery::Service(roles, dir / "spoof.json", 30); });
    fs::permissions(status, fs::perms::others_write, fs::perm_options::add);
    rejected([&] { Discovery::Service(roles, status, 30); });
#endif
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
        assert((options == std::vector<std::string>{"rememberLogin","mouse","confirmLaunch","language"}));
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
    checkDiscovery(dir / "fleet");
    if (argc == 6) checkDirectory(dir / "client", argv[2], argv[3], argv[4], argv[5]);
    checkSchemas();
    fs::remove_all(dir);
    std::cout << "Client mode, assignment, network binding and menu tests passed.\n";
}
