#include "../Source/PlanTopology.h"

#include <iostream>
#include <random>

namespace {
namespace fs = std::filesystem;
namespace Client = CanvasCore::Client;
using Client::LoadPlanTopology;
using Client::OwnerPlan::Json;
using Utils::Topology::Model;
using Utils::Topology::Node;

void require(bool ok) {
    if (!ok) throw std::logic_error("Unexpected plan topology");
}

std::string utf8(const fs::path& path) {
    const auto value = path.u8string();
    return std::string(value.begin(), value.end());
}

struct Workspace {
    fs::path root = fs::canonical(fs::temp_directory_path()) /
                    ("Plan topology " + std::to_string(std::random_device{}()));
    unsigned sequence = 0;
    Workspace() {
        require(fs::create_directory(root));
#ifndef _WIN32
        fs::permissions(root, fs::perms::owner_all);
#endif
    }
    ~Workspace() {
        std::error_code ec;
        fs::remove_all(root, ec);
    }
    std::string write(const std::string& data) {
        const auto path = root / ("test " + std::to_string(++sequence) + ".infraboot");
        Client::OwnerPlan::Import::Publish(path, data);
        return utf8(path);
    }
};

const Node& find(const Model& model, const std::string& id) {
    for (const auto& node : model.nodes) if (node.id == id) return node;
    throw std::logic_error("Missing node");
}

void checkDisplay(const Model& model) {
    std::string text = model.title + model.subtitle;
    std::vector<std::string> layers;
    for (const auto& node : model.nodes) {
        require(!node.kind.empty() && !node.host.empty() && !node.detail.empty());
        text += node.id + node.label + node.layer + node.kind + node.host + node.status + node.detail + node.action;
        if (layers.empty() || layers.back() != node.layer) layers.push_back(node.layer);
        for (const auto& link : node.links) {
            text += link;
            require(find(model, link).id != node.id);
        }
    }
    require(layers == std::vector<std::string>{"Data", "Control", "Services", "Edge"});
    for (const auto secret : {"never-display", "github.com", "keyforge://", ".env", "@celestia/", ".git", "https://"})
        require(text.find(secret) == text.npos);
}

void reject(const std::string& path, bool preview = false) {
    try { LoadPlanTopology(path, preview); }
    catch (const std::runtime_error& error) {
        require(std::string(error.what()).find("never-display") == std::string::npos);
        return;
    }
    throw std::logic_error("Invalid selection accepted");
}

void owner(Workspace& workspace) {
    const auto example = Client::OwnerPlan::Import::Path(Client::PlanExamplePath());
    const auto bytes = Client::OwnerPlan::Import::ReadSource(example);
    const auto preview = LoadPlanTopology("", true);
    require(LoadPlanTopology(utf8(example), true).nodes.size() == preview.nodes.size());
    require(preview.nodes.size() == 22);
    checkDisplay(preview);
    for (const auto& node : preview.nodes) require(node.action == "Import example");
    require(find(preview, "mariadb").kind == "Native");
    require(find(preview, "auth-api").kind == "Container");
    require(find(preview, "auth-api").status == "Configured");
    require(find(preview, "gateway").links ==
            std::vector<std::string>{"auth-api", "celestia", "keyforge", "postgresql", "redis"});
    require(find(preview, "wireguard").links.empty());
    require(find(preview, "portfolio-api").status == "Missing");
    require(find(preview, "portfolio-api").detail == "Missing Commit, Domain");
    require(find(preview, "portfolio-web").detail == "Missing Commit, Domain");
    require(find(preview, "portfolio-web").links == std::vector<std::string>{"portfolio-api"});
    auto plan = Json::parse(bytes);
    plan["owner_email"] = "never-display@example.org";
    for (auto& node : plan["nodes"]) {
        if (node.at("id") == "studio-web") node["source"]["enabled"] = false;
        if (node.at("id") == "auth-api") {
            auto& source = node["source"];
            source["repository"] = "https://github.com/example/never-display.git";
            source["domain"] = "never-display.example.test";
            source["env_file"] = "env/never-display.env";
        }
    }
    std::reverse(plan["nodes"].begin(), plan["nodes"].end());
    const auto draft = workspace.write(plan.dump());
    const auto model = LoadPlanTopology(draft, false);
    checkDisplay(model);
    require(find(model, "studio-web").status == "Disabled");
    require(find(model, "studio-web").action == "Edit service");
    require(find(model, "mariadb").status == "Planned");
    require(find(model, "mariadb").action == "Edit service");
    require(find(model, "auth-api").action == "Edit service");
    require(find(model, "portfolio-api").action == "Edit service");
    require(find(model, "gateway").host == "10.77.240.1");
    require(Client::OwnerPlan::Import::ReadSource(example) == bytes);
    require(Client::OwnerPlan::Import::ReadSource(Client::OwnerPlan::Import::Path(draft)) == plan.dump());
    reject(draft, true);

    const auto changed = [&](auto change) {
        auto copy = plan;
        change(copy);
        reject(workspace.write(copy.dump()));
    };
    changed([](Json& p) { p["version"] = 1; });
    changed([](Json& p) { p["catalog"]["base_url"] = "https://never-display.test"; });
    changed([](Json& p) { p["catalog"]["fingerprint"] = std::string(64, '0'); });
    changed([](Json& p) { p["nodes"][0]["id"] = "never-display"; });
    changed([](Json& p) { p["nodes"][0]["target"] = "never-display"; });
    changed([](Json& p) { p["nodes"][0].erase("source"); });
    changed([](Json& p) { p["edges"].push_back({{"from", "gateway"}, {"to", "stalwart"}}); });
    changed([](Json& p) { p["edges"].erase(0); });
    changed([](Json& p) { p["edges"][0]["to"] = "never-display"; });
    changed([](Json& p) { p["edges"][0] = p["edges"][1]; });
    reject(workspace.write("{\"version\":2," + plan.dump().substr(1)));
    reject(workspace.write("{\"never-display\":"));
    reject(workspace.write(std::string(1024, '[')));
    reject(workspace.write(bytes + '\0'));
    reject("");
    reject("relative.infraboot");
    reject(utf8(workspace.root / "no-draft.infraboot"));
#ifndef _WIN32
    const fs::path file(draft);
    const auto linked = workspace.root / "link.infraboot";
    fs::create_symlink(file, linked);
    reject(utf8(linked));
    const auto alias = workspace.root / "directory";
    fs::create_directory_symlink(workspace.root, alias);
    reject(utf8(alias / file.filename()));
    fs::permissions(file, fs::perms::others_read, fs::perm_options::add);
    reject(draft);
    fs::permissions(file, fs::perms::owner_read | fs::perms::owner_write);
    fs::create_hard_link(file, workspace.root / "hardlink.infraboot");
    reject(draft);
    std::ofstream(workspace.root / "oversize.infraboot") << std::string(Client::OwnerPlan::Limit + 1, ' ');
    fs::permissions(workspace.root / "oversize.infraboot", fs::perms::owner_read | fs::perms::owner_write);
    reject(utf8(workspace.root / "oversize.infraboot"));
#endif
}

void local(Workspace& workspace, const std::string& optionalGeneratedPlan) {
    // Integration mode accepts output of control.mjs create <plan> local storage-api.
    const auto model = [&](const Json& plan) { return LoadPlanTopology(workspace.write(plan.dump()), false); };
    if (!optionalGeneratedPlan.empty()) {
        const auto actual = LoadPlanTopology(optionalGeneratedPlan, false);
        checkDisplay(actual);
        require(actual.nodes.size() == 10);
        require(find(actual, "storage-api").links == std::vector<std::string>{"auth-api", "cdn"});
    }
    Json plan = {
        {"version", 2},
        {"catalog", {{"base_url", "https://localhost:8443"},
                     {"fingerprint", "00b1eeed9bc3fbba36ca0561da2d77e83fc0308fbb493b0f7451201548f25d6d"}}},
        {"nodes", Json::array()}, {"edges", Json::array()},
    };
    for (const auto id : {"keyforge", "mariadb", "redis", "rabbitmq", "auth-api", "gateway", "celestia", "registry"})
        plan["nodes"].push_back({{"id", id}, {"target", "local"}, {"install", "container"}});
    for (const auto dep : {"mariadb", "redis", "keyforge"})
        plan["edges"].push_back({{"from", "auth-api"}, {"to", dep}});
    for (const auto id : {"gateway", "celestia"})
        plan["edges"].push_back({{"from", id}, {"to", "auth-api"}});
    plan["nodes"][0]["target"] = "node-01.example.test";
    plan["nodes"][0]["credential_ref"] = "keyforge://never-display/example";
    plan["nodes"][4]["configuration"] = {{"extension_id", "novaauthenticationproviderservice"},
                                          {"schema_version", 1}, {"values", {{"APP_URL", "never-display"}}}};
    const auto result = model(plan);
    checkDisplay(result);
    require(result.nodes.size() == 8);
    for (const auto& node : result.nodes) require(node.status == "Planned" && node.action == "Edit service");
    require(find(result, "keyforge").host == "node-01.example.test");
    require(find(result, "gateway").host == "local");
    require(find(result, "gateway").links == std::vector<std::string>{"auth-api"});
    for (const auto host : {"127.0.0.256", "0.1.1", "01.2.3.4", "user@host", "a..b", "-host", "host.", "host\n"}) {
        plan["nodes"][0]["target"] = host;
        reject(workspace.write(plan.dump()));
    }
    plan["nodes"][0]["target"] = "10.0.0.1";
    require(find(model(plan), "keyforge").host == "10.0.0.1");
    plan["nodes"][0]["source"] = {{"domain", "never-display"}};
    reject(workspace.write(plan.dump()));
    plan["nodes"][0].erase("source");
    plan["edges"][0]["to"] = "gateway";
    reject(workspace.write(plan.dump()));
}
} // namespace

int main(int argc, char** argv) {
    Workspace workspace;
    owner(workspace);
    local(workspace, argc > 1 ? argv[1] : "");
    std::cout << "Plan topology tests passed.\n";
}
