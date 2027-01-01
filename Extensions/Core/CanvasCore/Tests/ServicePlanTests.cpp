#include "../Source/ServicePlan.h"

#include <cassert>
#include <fstream>
#include <iostream>

namespace {
namespace fs = std::filesystem;
using namespace CanvasCore::Client::OwnerPlan;

template <class F> void reject(F attempt) {
    try { attempt(); } catch (const std::exception&) { return; }
    throw std::logic_error("Unsafe owner plan accepted");
}

std::string bytes(const fs::path& path) {
    std::ifstream input(path, std::ios::binary);
    return std::string(std::istreambuf_iterator<char>(input), std::istreambuf_iterator<char>());
}

void testImport(const fs::path& example, const fs::path& root) {
    const auto downloads = root / "Downloads";
    fs::create_directory(downloads);
    const auto source = downloads / "Plan 'from downloads'.infraboot";
    fs::copy_file(example, source);
#ifndef _WIN32
    fs::permissions(source, static_cast<fs::perms>(0644));
    reject([&] { Draft notPrivate(source); });
#endif
    const auto original = bytes(source);
    const auto workspace = root / "Private workspace";
    const auto target = workspace / "owner.infraboot";
    const auto import = [&](const fs::path& file) {
        return Import::Path(ImportOwnerPlan(workspace.string(), file.string()));
    };
    const auto imported = import(source);
    assert(imported == target && !fs::equivalent(source, target));
#ifndef _WIN32
    assert(SetupWorkspace(workspace.string() + "/") == workspace.string());
    assert(ImportOwnerPlan(workspace.string() + "/", source.string()) == target.string());
#endif
    assert(bytes(target) == original && bytes(source) == original);
    assert(import(source) == imported && fs::hard_link_count(target) == 1);
    Draft editor(imported);
    assert(editor.Incomplete() > 0);
#ifndef _WIN32
    assert((fs::status(source).permissions() & fs::perms::all) == static_cast<fs::perms>(0644));
    assert((fs::status(target).permissions() & fs::perms::all) == static_cast<fs::perms>(0600));
    assert((fs::status(workspace).permissions() & fs::perms::all) == static_cast<fs::perms>(0700));
#endif
    editor.services.at(7).enabled = !editor.services.at(7).enabled;
    editor.Save();
    const auto edited = bytes(target);
    assert(edited != original);
    reject([&] { import(source); });
    assert(bytes(target) == edited && bytes(source) == original);

    const auto untouched = root / "Unused";
    const auto invalid = [&](const fs::path& file) {
        try {
            ImportOwnerPlan(untouched.string(), file.string());
        } catch (const std::runtime_error&) {
            assert(!fs::exists(untouched));
            return;
        }
        throw std::logic_error("Invalid download imported");
    };
    invalid(root);
    invalid("file.infraboot");
    invalid(root / "Downloads/../Downloads" / source.filename());
    reject([&] { ImportOwnerPlan("relative", source.string()); });
    reject([&] { ImportOwnerPlan(workspace.string(), source.string() + std::string("\0.infraboot", 11)); });
    const auto wrong = downloads / "owner.json";
    fs::copy_file(source, wrong);
    invalid(wrong);
    const auto bad = downloads / "invalid.infraboot";
    const auto malformed = [&](const std::string& data) {
        std::ofstream(bad, std::ios::binary) << data;
        invalid(bad);
    };
    malformed("");
    malformed(std::string(Limit + 1, ' '));
    malformed(original + '\0');
    malformed("{\"version\":2," + original.substr(original.find('{') + 1));
    const auto valid = Json::parse(original);
    const auto changed = [&](auto change) {
        auto document = valid;
        change(document);
        malformed(document.dump());
    };
    changed([](Json& plan) { plan["version"] = 1; });
    changed([](Json& plan) { plan["catalog"]["base_url"] = "https://other.invalid"; });
    changed([](Json& plan) { plan["catalog"]["fingerprint"] = "broken"; });
    changed([](Json& plan) { plan["nodes"][0]["target"] = "external.invalid"; });
    changed([](Json& plan) { plan["nodes"][0]["secret"] = "secret"; });
    changed([](Json& plan) { plan["nodes"][0]["configuration_depth"] = "custom"; });
    changed([](Json& plan) { plan["nodes"][0]["runtime"] = {{"cpu_shares", 256}}; });
    changed([](Json& plan) { plan["nodes"][8]["app_key_ref"] = "base64:example"; });
    changed([](Json& plan) { plan["nodes"][8]["app_key_ref"] = "keyforge://novaverse/APP_KEY"; });
    changed([](Json& plan) { plan["nodes"][8]["app_key_policy"] = "create"; });
    changed([](Json& plan) { plan["nodes"].back()["source"]["env_file"] = "env/../../data.env"; });
    changed([](Json& plan) { plan["edges"][0]["to"] = "missing"; });
    changed([](Json& plan) { plan["edges"].push_back(plan["edges"][0]); });
#ifndef _WIN32
    fs::create_symlink(source, downloads / "linked.infraboot");
    invalid(downloads / "linked.infraboot");
    fs::create_directory_symlink(downloads, root / "alias");
    invalid(root / "alias" / source.filename());
    fs::create_hard_link(source, downloads / "hard.infraboot");
    invalid(source);
    fs::remove(downloads / "hard.infraboot");
    fs::permissions(source, static_cast<fs::perms>(0666));
    invalid(source);
    fs::permissions(source, static_cast<fs::perms>(0644));
    const auto fifo = downloads / "blocked.infraboot";
    if (mkfifo(fifo.c_str(), 0600)) throw std::runtime_error("Cannot create test FIFO");
    invalid(fifo);
    const auto unsafe = root / "unsafe";
    fs::create_directory(unsafe);
    fs::permissions(unsafe, static_cast<fs::perms>(0777));
    reject([&] { ImportOwnerPlan(unsafe.string(), source.string()); });
    fs::permissions(unsafe, static_cast<fs::perms>(0755));
    reject([&] { ImportOwnerPlan(unsafe.string() + "/", source.string()); });
    reject([&] { SetupWorkspace(unsafe.string() + "/"); });
    assert(fs::is_empty(unsafe));
    fs::permissions(unsafe, static_cast<fs::perms>(0700));
    fs::create_directory_symlink(unsafe, root / "linked-workspace");
    reject([&] { SetupWorkspace((root / "linked-workspace").string() + "/"); });
    reject([&] { ImportOwnerPlan((root / "linked-workspace").string(), source.string()); });
    reject([&] { ImportOwnerPlan((root / "linked-workspace/new").string(), source.string()); });
    assert(fs::is_empty(unsafe));
    const auto occupied = unsafe / "owner.infraboot";
    fs::create_symlink(target, occupied);
    reject([&] { ImportOwnerPlan(unsafe.string(), source.string()); });
    assert(fs::is_symlink(occupied) && bytes(target) == edited);
    fs::remove(occupied);
    fs::copy_file(source, occupied);
    fs::permissions(occupied, static_cast<fs::perms>(0644));
    reject([&] { ImportOwnerPlan(unsafe.string(), source.string()); });
    assert(bytes(occupied) == original);
#endif
}
} // namespace

int main(int argc, char** argv) {
    if (argc != 3) throw std::logic_error("Pass the example plan and an empty private test directory.");
    const auto root = fs::canonical(argv[2]);
    assert(fs::is_empty(root));
    testImport(argv[1], root);
    assert(CanonicalField("domain", " https://My.Site.Example./ ") == "my.site.example");
    assert(CanonicalField("domain", "https://site.test/path") == "https://site.test/path");
    assert(CanonicalField("domain", "https://site.test:123") == "https://site.test:123");
    assert(CanonicalField("repository", "https://github.com/team/site/") == "https://github.com/team/site.git");
    assert(CanonicalField("repository", "git@github.com:team/site") == "git@github.com:team/site.git");
    assert(CanonicalField("repository", "https://github.com/team/site/tree/master/Backend/") ==
           "https://github.com/team/site/tree/master/Backend");
    assert(CanonicalField("ref", std::string(40, 'A')) == std::string(40, 'a'));
    auto plan = root / "draft.infraboot";
    fs::copy_file(argv[1], plan);
    fs::permissions(plan, fs::perms::owner_read | fs::perms::owner_write);
    Draft editor(plan), other(plan);
    assert(editor.services.size() == 22 && editor.Incomplete() > 0);
    for (const auto& entry : editor.services) assert(entry.depth == "auto");
    auto& auth = editor.services.front();
    assert(auth.id == "auth-api" && auth.Laravel());
    auth.values[2].clear();
    auth.FillDefaults();
    assert(auth.values[2] == ".");
    auth.depth = "advanced";
    assert(auth.Missing() == "APP_KEY (KeyForge)");
    auth.keyPolicy = "create";
    assert(auth.Missing().empty());
    auto& gateway = *std::find_if(editor.services.begin(),editor.services.end(),
                                 [](const auto& e) { return e.id == "gateway"; });
    gateway.depth = "advanced";
    assert(!gateway.source && gateway.Missing() == "CPU shares");
    gateway.cpuShares = "0";
    reject([&] { editor.Save(); });
    gateway.cpuShares = "4096";
    gateway.restart = "always";
    assert(gateway.Missing().empty());
    const auto before = Json::parse(std::ifstream(plan));
    auto& service = editor.services.at(7);
    service.enabled = true;
    service.values = {"git@github.com:example/site.git", std::string(40, 'b'), ".",
                      "Dockerfile", "env/website.env", "web.example.test", "3000"};
    assert(service.Missing().empty());
    editor.Save();
    const auto after = Json::parse(std::ifstream(plan));
    assert(before.at("edges") == after.at("edges") && before.at("catalog") == after.at("catalog"));
    assert(Draft(plan).services.at(7).values == service.values);
    assert(after.at("nodes").at(gateway.node).at("runtime").at("cpu_shares") == 4096);
    assert(after.at("nodes").at(gateway.node).at("runtime").at("restart") == "always");
    assert(after.at("nodes").at(auth.node).at("app_key_ref") == "keyforge://auth-api/APP_KEY");
    assert(Draft(plan).services.front().keyPolicy == "create");
    assert(Draft(plan).services.front().depth == "advanced");
    assert(!fs::exists(root / "env"));
    reject([&] { other.Save(); });
    service.values[4] = "env/../../data.env";
    reject([&] { editor.Save(); });
    service.values[4] = "env/website.env";
    service.values[0] = "https://user@github.com/example/site.git";
    reject([&] { editor.Save(); });
    service.values[0] = "";
    assert(service.Missing() == "Repository");
    service.enabled = false;
    assert(service.Missing().empty());
    editor.Save();
    assert(!Draft(plan).services.at(7).enabled);
#ifndef _WIN32
    assert((fs::status(plan).permissions() & fs::perms::all) ==
           (fs::perms::owner_read | fs::perms::owner_write));
    const auto alias = root / "alias.infraboot";
    fs::create_symlink(plan, alias);
    reject([&] { Draft bad(alias); });
    fs::rename(plan, root / "original.infraboot");
    fs::create_symlink(root / "original.infraboot", plan);
    reject([&] { editor.Save(); });
    assert(fs::is_symlink(plan));
#endif
    std::cout << "Owner plan private import, round-trip, disabled services, missing fields and protected saves passed.\n";
}
