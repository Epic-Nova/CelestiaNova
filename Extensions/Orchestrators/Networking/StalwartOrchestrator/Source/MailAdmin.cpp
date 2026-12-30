#include "MailAdmin.h"
#ifdef __linux__
#include "../../Compose.h"
#include "Core/ExtensionRegistry.h"
#include "SchemaEditor.h"
#include <algorithm>
#include <map>
#include <set>
#include <stdexcept>

namespace Stalwart {
namespace {
namespace Private = Core::PrivateDirectory;
using Json = nlohmann::json;
using Fields = std::set<std::string>;
const std::map<std::string, Fields> Required{
    {"domain-list", {}}, {"domain-create", {"name"}}, {"domain-enable", {"id"}},
    {"domain-disable", {"id", "confirm"}}, {"domain-delete", {"id", "confirm"}},
    {"user-list", {}}, {"user-create", {"domainId", "name", "credential"}},
    {"user-rename", {"id", "name", "confirm"}}, {"user-quota", {"id", "quotaMiB"}},
    {"user-delete", {"id", "confirm"}}, {"user-lock", {"id", "confirm"}},
    {"user-unlock", {"id", "confirm"}}, {"alias-list", {"id"}},
    {"alias-create", {"id", "name", "confirm"}}, {"alias-delete", {"id", "name", "confirm"}},
    {"alias-enable", {"id", "name", "confirm"}}, {"alias-disable", {"id", "name", "confirm"}}
};

void Require(bool ok, const char* message) {
    if (!ok) throw std::invalid_argument(message);
}
bool Token(const std::string& text, size_t max, bool id = false) {
    return !text.empty() && text.size() <= max && text.front() != '-' &&
        text.find_first_not_of(id ? "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_" :
                                    "abcdefghijklmnopqrstuvwxyz0123456789-") == std::string::npos;
}
void Domain(const std::string& name) {
    Require(!name.empty() && name.size() <= 253 && name.find('.') != std::string::npos && name.back() != '.',
            "Supply a full lowercase domain.");
    std::istringstream labels(name);
    for (std::string label; std::getline(labels, label, '.');)
        Require(Token(label, 63) && label.back() != '-', "Invalid domain label.");
}
void Validate(const Json& request) {
    Require(request.is_object() && request.size() == 2 && Token(request.value("profile", ""), 32) &&
            request.at("actions").is_array() && request.at("actions").size() == 1, "Supply one mail action and a profile.");
    const auto& item = request.at("actions").front();
    const auto op = item.value("operation", "");
    Require(Required.count(op), "Unsupported mail action.");
    const auto& fields = Required.at(op);
    for (const auto& k : fields) if (!item.contains(k)) throw std::invalid_argument("Required field: " + k);
    for (const auto& field : item.items()) {
        const auto& k = field.key();
        const auto& v = field.value();
        Require(k == "operation" || fields.count(k) || (k == "position" && fields.empty()), "Unexpected field for this operation.");
        if (k == "quotaMiB") Require(v.is_number_unsigned() && v > 0 && v <= 16777216, "Invalid quota in MiB.");
        else if (k == "position") Require(v.is_number_unsigned() && v <= 2147483647, "Invalid list position.");
        else {
            const auto text = v.get<std::string>();
            if (k == "credential") Require(Token(text, 32), "Provide a KeyForge credential identifier.");
            if (k == "domainId" || k == "id") Require(Token(text, 64, true), "Invalid registry object ID.");
            if (k == "confirm") Require(!text.empty() && text.size() <= 253, "Confirm with the current name.");
            if (k == "name") {
                if (op == "domain-create") Domain(text);
                else Require(!text.empty() && text.size() <= 64 && text.front() != '.' && text.back() != '.' &&
                    text.find("..") == std::string::npos &&
                    text.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789._-") == std::string::npos,
                    "Use a simple lowercase mailbox name without the domain.");
            }
        }
    }
}

// One method per request, scoped to the local Compose service. Only the
// protected stdin stream carries credentials, never the Docker arguments.
class Registry {
    std::vector<std::string> arguments;
    std::string config;
public:
    Registry(const std::filesystem::path& directory, const std::string& profile, const std::string& login)
        : arguments(Networking::ComposeArguments(directory, "celestia-mail-" + profile)) {
        Require(login.find(':') != std::string::npos && login.front() != ':' && login.back() != ':' &&
                login.find_first_of("\r\n\0", 0, 3) == std::string::npos && login.size() <= 1024, "Invalid management credential.");
        config = "user = " + Json(login).dump() + "\n";
        arguments.insert(arguments.end(), {"exec", "-T", "mail", "/usr/bin/curl", "-q", "--noproxy", "*",
            "-fsS", "--max-time", "15", "--config", "-", "-H", "Content-Type: application/json",
            "http://127.0.0.1:8080/jmap/"});
    }

    Json Call(const std::string& method, const Json& params) const {
        const Json request{{"using", {"urn:ietf:params:jmap:core", "urn:stalwart:jmap"}},
                           {"methodCalls", Json::array({Json::array({method, params, "manage"})})}};
        const auto result = Core::LocalProcess::RunWithInput(Networking::Tool("docker"), arguments,
            config + "data = " + Json(request.dump()).dump() + "\n");
        if (result.exitCode || !result.error.empty())
            throw std::runtime_error("Private Stalwart API unavailable. Verify login, profile and service state before retrying.");
        const auto response = Json::parse(result.output, nullptr, false);
        Require(response.is_object() && response.contains("methodResponses"), "Invalid Stalwart reply.");
        const auto& reply = response.at("methodResponses").at(0);
        Require(reply.at(0) == method && reply.at(2) == "manage", "Stalwart rejected this registry operation.");
        return reply.at(1);
    }
    Json Get(const std::string& kind, const Json& ids, bool aliases = false) const {
        Json fields = {"id", "name"};
        if (kind == "x:Domain") fields.push_back("enable");
        else {
            for (const auto* key : {"@type", "domainId", "roles", "quotas", "permissions"}) fields.push_back(key);
            if (aliases) fields.push_back("aliases");
        }
        const auto response = Call(kind + "/get", {{"ids", ids}, {"properties", fields}});
        auto entries = Json::array();
        for (const auto& item : response.at("list")) {
            Json row = Json::object();
            for (const auto& f : fields) {
                auto k = f.get<std::string>();
                if (item.contains(k)) row[k] = item.at(k);
            }
            entries.push_back(row);
        }
        return entries;
    }
};

std::string LoginPolicy(const Json& row) {
    if (!row.contains("permissions")) return "custom";
    const auto& permissions = row.at("permissions");
    const auto mode = permissions.value("@type", "");
    if (mode == "Inherit") return "inherited";
    if (mode != "Merge" || permissions.at("enabledPermissions").contains("authenticate")) return "custom";
    return permissions.at("disabledPermissions").value("authenticate", false) ? "locked" : "inherited";
}

// x:Account aliases form a map with numeric keys. Patch only the matched slot.
// Limit the basic editor to this mailbox's domain; tenant changes belong in Stalwart.
Json AliasPatch(const std::string& op, const std::string& name, const Json& row) {
    Require(row.at("name") != name, "An alias cannot be the primary mailbox name.");
    const auto& aliases = row.at("aliases");
    const auto& domain = row.at("domainId");
    std::string slot;
    for (const auto& entry : aliases.items()) {
        if (entry.value().at("domainId") == domain && entry.value().at("name") == name) {
            Require(slot.empty() && !entry.key().empty() && entry.key().find_first_not_of("0123456789") == std::string::npos,
                    "Invalid or ambiguous mailbox alias.");
            slot = entry.key();
        }
    }
    if (op == "alias-create") {
        Require(slot.empty(), "Alias already assigned.");
        size_t index = 0;
        while (aliases.contains(std::to_string(index))) ++index;
        return {{"aliases/" + std::to_string(index), {{"name", name}, {"domainId", domain}, {"enable", true}}}};
    }
    Require(!slot.empty(), "Alias missing from this mailbox domain.");
    const std::string key = "aliases/" + slot;
    if (op == "alias-delete") return {{key, nullptr}};
    Require(op == "alias-enable" || op == "alias-disable", "Unknown alias operation.");
    return {{key + "/enable", op == "alias-enable"}};
}

Json Execute(const Json& request, const Credential& secret) {
    const auto profile = request.at("profile").get<std::string>();
    const auto& item = request.at("actions").front();
    const auto op = item.at("operation").get<std::string>();
    const bool alias = op.rfind("alias-", 0) == 0;
    const bool user = alias || op.rfind("user-", 0) == 0;
    const std::string kind = user ? "x:Account" : "x:Domain";
    const auto directory = Private::Require(Private::Require(Private::Root("CELESTIA_RUNTIME_ROOT") / "stalwart") / profile);
    const Private::Lock lock(directory);
    Require(Json::parse(Private::Read(directory / "node.json")).at("profile") == profile, "Invalid profile.");
    const Registry api(directory, profile, secret("management/" + profile));
    if (op == "domain-list" || op == "user-list") {
        const auto pos = item.value("position", 0u);
        auto ids = api.Call(kind + "/query", {{"position", pos}, {"limit", 50}}).at("ids");
        auto rows = api.Get(kind, ids);
        if (user) for (auto& row : rows) {
            row["loginPolicy"] = LoginPolicy(row);
            row.erase("permissions");
        }
        return {{"status", "listed"}, {"position", pos}, {"count", ids.size()}, {"items", rows}};
    }
    if (op == "domain-create" || op == "user-create") {
        Json data{{"name", item.at("name")}};
        if (user) {
            const auto password = secret("mailbox/" + profile + "/" + item.at("credential").get<std::string>());
            Require(password.size() >= 24 && password.size() <= 512, "Expected a 24-512 character mailbox credential.");
            data["@type"] = "User";
            data["roles"] = {{"@type", "User"}};
            data["domainId"] = item.at("domainId");
            data["credentials"] = {{"0", {{"@type", "Password"}, {"secret", password}}}};
        } else {
            for (auto k : {"certificateManagement", "dnsManagement", "dkimManagement"}) data[k] = {{"@type", "Manual"}};
        }
        const auto result = api.Call(kind + "/set", {{"create", {{"entry", data}}}});
        Require(result.contains("created") && result.at("created").contains("entry"), "Stalwart refused creation. Check uniqueness and permissions.");
        return {{"status", "created"}, {"id", result.at("created").at("entry").at("id")}, {"name", item.at("name")}};
    }
    const auto id = item.at("id").get<std::string>();
    const auto records = api.Get(kind, Json::array({id}), alias);
    Require(records.size() == 1 && records.front().at("id") == id, "Registry object missing.");
    const auto& row = records.front();
    if (user) Require(row.value("@type", "") == "User" && row.at("roles").value("@type", "") == "User",
                      "Only ordinary mailbox users can be edited here.");
    if (item.contains("confirm")) Require(item.at("confirm") == row.at("name"), "Current name does not match confirmation.");
    if (op == "user-delete" || op == "domain-delete") {
        const auto result = api.Call(kind + "/set", {{"destroy", Json::array({id})}});
        Require(result.value("destroyed", Json::array()) == Json::array({id}), "Deletion refused. Check dependencies.");
        return {{"status", "deleted"}, {"id", id}};
    }
    Json delta;
    if (alias) {
        const auto& aliases = row.at("aliases");
        Require(aliases.is_object(), "Unexpected mailbox aliases.");
        if (op == "alias-list") {
            Json entries = Json::array();
            for (const auto& entry : aliases) {
                if (entry.at("domainId") == row.at("domainId"))
                    entries.push_back({{"name", entry.at("name")}, {"enable", entry.at("enable")}});
            }
            return {{"status", "listed"}, {"domainId", row.at("domainId")}, {"id", id},
                    {"count", entries.size()}, {"items", entries}};
        }
        delta = AliasPatch(op, item.at("name"), row);
    } else if (op == "user-lock" || op == "user-unlock") {
        const bool lockLogin = op == "user-lock";
        const auto policy = LoginPolicy(row);
        Require(policy != "custom", "Edit custom login permissions in the private panel.");
        if ((policy == "locked") == lockLogin) return {{"status", "unchanged"}, {"id", id}};
        // Stalwart 1.4 models a login ban as an override of the authenticate permission.
        // On unlock let the role determine access. Never grant a new permission.
        if (row.at("permissions").at("@type") == "Inherit")
            delta = {{"permissions", {{"@type", "Merge"}, {"disabledPermissions", {{"authenticate", true}}}}}};
        else delta = {{"permissions/disabledPermissions/authenticate", lockLogin ? Json(true) : Json(nullptr)}};
    } else if (op == "user-rename") delta = {{"name", item.at("name")}};
    else if (op == "user-quota") delta = {{"quotas/maxDiskQuota", item.at("quotaMiB").get<uint64_t>() * 1048576}};
    else delta = {{"enable", op == "domain-enable"}};
    const auto result = api.Call(kind + "/set", {{"update", {{id, delta}}}});
    Require(result.contains("updated") && result.at("updated").contains(id), "Stalwart refused the update.");
    return {{"status", "updated"}, {"id", id}};
}
}

Json Manage(const std::string& flag, const std::string& value, const std::string& schema,
            const Credential& secret, const std::function<bool()>& local) {
    Json request;
    if (flag == "stalwart-edit") {
        Require(Token(value, 32) && isatty(STDIN_FILENO) && isatty(STDOUT_FILENO), "Supply a profile and use a terminal.");
        auto* editor = dynamic_cast<CanvasCore::ISchemaEditor*>(Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("canvascore"));
        Require(editor != nullptr, "CanvasCore is unavailable.");
        const Json draft{{"profile", value}, {"actions", Json::array()}};
        const auto edit = editor->EditCollection({"Stalwart / " + value, schema, "actions", draft.dump(),
            [](const std::string& input) -> std::string {
                try { Validate(Json::parse(input)); return {}; }
                catch (const std::invalid_argument& error) { return error.what(); }
                catch (...) { return "Invalid management request."; }
            }});
        if (!edit || (local && !local())) return {{"status", "cancelled"}};
        request = Json::parse(*edit);
    } else {
        request = Json::parse(Private::Read(value, 8192), nullptr, false);
    }
    try {
        Validate(request);
        if (local && !local()) return {{"status", "cancelled"}};
        return Execute(request, secret);
    } catch (const Json::exception&) {
        throw std::runtime_error("Invalid mail request or unexpected registry response.");
    }
}
}
#endif
