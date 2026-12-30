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
} // namespace

int main(int argc, char** argv) {
    if (argc != 3) throw std::logic_error("Pass the example plan and an empty private test directory.");
    const auto root = fs::canonical(argv[2]);
    assert(fs::is_empty(root));
    auto plan = root / "draft.infraboot";
    fs::copy_file(argv[1], plan);
    fs::permissions(plan, fs::perms::owner_read | fs::perms::owner_write);
    Draft editor(plan), other(plan);
    assert(!editor.services.empty() && editor.Incomplete() > 0);
    const auto before = Json::parse(std::ifstream(plan));
    auto& service = editor.services.back();
    service.enabled = true;
    service.values = {"git@github.com:example/site.git", std::string(40, 'b'), ".",
                      "Dockerfile", "env/website.env", "web.example.test", "3000"};
    assert(service.Missing().empty());
    editor.Save();
    const auto after = Json::parse(std::ifstream(plan));
    assert(before.at("edges") == after.at("edges") && before.at("catalog") == after.at("catalog"));
    assert(Draft(plan).services.back().values == service.values);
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
    assert(!Draft(plan).services.back().enabled);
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
    std::cout << "Owner plan round-trip, disabled services, missing fields and protected saves passed.\n";
}
