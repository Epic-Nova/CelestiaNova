#include "InfrastructureDashboard.h"

#include <algorithm>
#include <charconv>
#include <stdexcept>

namespace AegisDashboard::Infrastructure {
namespace {

void Require(bool condition) {
    if (!condition) throw std::invalid_argument("Invalid infrastructure schema.");
}

std::string Text(const Json& item, const char* key, std::size_t limit = 160, bool optional = false) {
    if (optional && !item.contains(key)) return {};
    auto value = item.at(key).get<std::string>();
    Require(optional || !value.empty());
    // Labels and review text are never interpreted as terminal instructions.
    std::replace(value.begin(), value.end(), '\n', ' ');
    std::replace(value.begin(), value.end(), '\r', ' ');
    Require(value == SafeText(value, limit));
    return value;
}

std::string Id(const Json& item, const char* key = "id") {
    const auto id = Text(item, key);
    Require(id.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._:-") ==
        std::string::npos && id != "__proto__" && id != "constructor" && id != "prototype");
    return id;
}

const Json& List(const Json& item, const char* key, std::size_t limit) {
    static const Json empty = Json::array();
    const auto& list = item.contains(key) ? item.at(key) : empty;
    Require(list.is_array() && list.size() <= limit);
    return list;
}

std::optional<std::int64_t> Bound(const Json& item, const char* key) {
    if (!item.contains(key)) return {};
    const auto& value = item.at(key);
    Require(value.is_number_integer() && (!value.is_number_unsigned() || value.get<std::uint64_t>() <= INT64_MAX));
    return value.get<std::int64_t>();
}

Input ReadInput(const Json& def) {
    Input field;
    field.id = Id(def);
    field.label = Text(def, "label");
    field.type = Id(def, "type");
    field.required = def.value("required", false);
    field.min = Bound(def, "min");
    field.max = Bound(def, "max");
    Require(!field.min || !field.max || *field.min <= *field.max);
    Require(field.type == "text" || field.type == "number" || field.type == "textarea" ||
            field.type == "secret" || field.type == "select" || field.type == "archive");
    field.value = def.value("value", std::string{});
    Require(field.type != "secret" || field.value.empty());
    Require(field.type != "archive" || field.value.empty() || IsDigest(field.value));
    auto printable = field.value;
    if (field.type == "textarea") std::replace(printable.begin(), printable.end(), '\n', ' ');
    Require(printable == SafeText(printable, MaxBody));
    if (field.type == "select") {
        std::set<std::string> seen;
        for (const auto& option : List(def, "options", 256)) {
            const auto v = option.get<std::string>();
            Require(!v.empty() && v == SafeText(v, 256) && seen.insert(v).second);
            field.options.push_back(v);
        }
        Require(!field.options.empty() && (field.value.empty() || seen.count(field.value)));
    }
    return field;
}

Resource ReadResource(const Json& item) {
    Resource row;
    row.id = Id(item);
    row.section = Id(item, "section");
    row.name = Text(item, "name", 256);
    row.network = Id(item, "network");
    row.kind = Text(item, "kind");
    row.status = Text(item, "status");
    Require(row.status == "healthy" || row.status == "degraded" ||
            row.status == "offline" || row.status == "unknown");
    row.detail = Text(item, "detail", 4096, true);
    for (const auto& pair : List(item, "attributes", 256))
        row.attributes.emplace_back(Text(pair, "label"), Text(pair, "value", 8192, true));
    std::set<std::string> actions;
    for (const auto& def : List(item, "actions", 64)) {
        Command command;
        command.id = Id(def);
        Require(actions.insert(command.id).second);
        command.label = Text(def, "label");
        command.download = def.value("download", false);
        command.danger = def.value("danger", false);
        const bool keyResource = row.section == "vpn" || row.section == "certificates";
        const bool personal = row.section == "vpn" && row.id.rfind("key:vpn:", 0) == 0;
        const bool create = personal && row.id == "key:vpn:new" && command.id == "vpn.create";
        const bool revoke = personal && IsDigest(row.id.substr(8)) && command.id == "vpn.revoke";
        Require(keyResource == (command.download || revoke));
        if (revoke) Require(command.danger && !command.download);
        if (command.download)
            Require((command.id == "download" || create) && row.id.rfind("key:", 0) == 0);
        std::set<std::string> ids;
        for (const auto& input : List(def, "fields", 32)) {
            auto field = ReadInput(input);
            if (create && field.id == "device")
                Require(field.type == "text" && field.required && field.value.empty());
            else if (command.download || field.type == "secret")
                Require(command.download && field.type == "secret" && field.id == "otp" && field.required);
            if (field.type == "archive") {
                Require(field.id == "artifact" && command.id == "site.stage" && !command.download &&
                        row.id.rfind("site:", 0) == 0);
            }
            Require(ids.insert(field.id).second);
            command.fields.push_back(std::move(field));
        }
        if (row.section == "vpn")
            Require(command.fields.size() == (create ? 2 : revoke ? 0 : 1));
        row.actions.push_back(std::move(command));
    }
    return row;
}

} // namespace

bool IsDigest(std::string_view value) {
    return value.size() == 64 && value.find_first_not_of("0123456789abcdef") == value.npos;
}

bool IsControlBody(std::string_view body) {
    if (body.empty() || body.size() > UploadBody) return false;
    if (body.size() <= MaxBody) return true;
    const auto request = ParseJson(body);
    return request.is_object() && request.contains("action") && request.at("action") == "dashboard" &&
           request.contains("op") && request.at("op") == "upload";
}

void Inventory::Append(const Json& page) {
    Require(page.at("schema_version") == 1 && page.contains("sections") && page.contains("resources")
            && page.contains("networks"));
    // The menu and authorization scope must stay identical across pages.
    // Never infer an extra network from a resource's label or identifier.
    Json identity;
    for (const auto* key : {"environment", "deployment", "term", "revision", "sections", "networks"})
        identity[key] = page.at(key);
    if (cursor) Require(identity == scope);
    std::set<std::string> sectionIds, networkIds;
    for (const auto& item : List(page, "sections", 64)) {
        ResourceMenu menu{Id(item), Text(item, "label"), Text(item, "description", 512, true),
                          Text(item, "empty", 512, true), Text(item, "state", 16, true)};
        Require(sectionIds.insert(menu.id).second);
        Require(menu.state.empty() || menu.state == "ready" || menu.state == "empty" ||
                menu.state == "unavailable");
        if (!cursor) sections.push_back(std::move(menu));
    }
    for (const auto& item : List(page, "networks", 128)) {
        const auto id = Id(item);
        const auto party = Id(item, "party");
        Require(networkIds.insert(id).second &&
                (party == "internal" || party == "first" || party == "second" || party == "third"));
        if (!cursor) networks.emplace_back(id, Text(item, "label") + " · " + party + " / " + id);
    }
    if (!cursor) scope = std::move(identity);
    const auto start = resources.size();
    for (const auto& item : List(page, "resources", 512)) {
        auto row = ReadResource(item);
        Require(ids.insert(row.id).second && sectionIds.count(row.section) &&
                networkIds.count(row.network) && resources.size() < 2048);
        resources.push_back(std::move(row));
    }
    if (page.contains("next_cursor") && !page.at("next_cursor").is_null()) {
        auto next = page.at("next_cursor");
        Require(next.is_number_unsigned() && next.get<std::uint64_t>() == resources.size() && next < 2048 &&
                start != resources.size());
        cursor = next.get<std::size_t>();
    } else cursor = 0;
}

Review ReadReview(const Json& response) {
    Review review{Text(response, "ticket"), Text(response, "preview", 4096)};
    Require(response.at("expires_in") == 30 && review.ticket.size() == 43 &&
            review.ticket.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-") ==
                std::string::npos);
    return review;
}

std::string Message(const Json& response) {
    return Text(response, "message", 4096);
}

// ValveCore rejects at the Gateway before forwarding. A forwarded Primary
// error, an ambiguous transport failure or a lost receipt cannot be replayed.
unsigned UploadBackoffSeconds(const Core::SecureHttpsResponse& response, unsigned retries) {
    if (retries >= 2 || !response.transportSucceeded || response.statusCode != 429 ||
        !IsJsonMediaType(response.contentType)) return 0;
    const auto body = ParseJson(response.body);
    if (!body.is_object() || !body.contains("version") || body.at("version") != 1 ||
        !body.contains("schema_version") || body.at("schema_version") != 1 ||
        !body.contains("error")) return 0;
    const auto& error = body.at("error");
    if (!error.is_object() || !error.contains("code") || error.at("code") != "rate_limited") return 0;
    return 1u << retries;
}

std::string Error(unsigned long status) {
    switch (status) {
        case 400: case 422: return "Invalid inputs. Refresh and review the current action fields.";
        case 401: return "Session expired or invalid. Sign in again and check the current state.";
        case 403: return "Access denied. Check your account, device and required approvals.";
        case 404: return "Infrastructure controls are unavailable on this Gateway.";
        case 409: return "Revision or approval changed. Reload and review again.";
        case 413: return "Request too large. Shorten the fields.";
        case 429: return "Too many requests. Wait before refreshing.";
        default: return "No verified receipt. Reload the current state before retrying.";
    }
}

Json Submission(const Resource& resource, const Command& action, const std::vector<std::string>& values) {
    Require(values.size() == action.fields.size());
    Json inputs = Json::object();
    for (std::size_t i = 0; i < values.size(); ++i) {
        const auto& def = action.fields[i];
        const auto& value = values[i];
        if (value.empty() && def.required)
            throw std::invalid_argument(def.label + " is required.");
        if (!value.empty()) {
            if (value.size() > MaxBody)
                throw std::invalid_argument(def.label + " is too long.");
            std::int64_t amount = std::count_if(value.begin(), value.end(),
                [](unsigned char ch) { return (ch & 0xc0) != 0x80; });
            if (def.type == "secret" &&
                (value.size() != 6 || value.find_first_not_of("0123456789") != std::string::npos))
                throw std::invalid_argument("Enter the six-digit code for your own account.");
            if (def.type == "archive" && !IsDigest(value))
                throw std::invalid_argument("Provide a staged SHA-256 digest.");
            if (def.type == "number") {
                const auto* end = value.data() + value.size();
                const auto parsed = std::from_chars(value.data(), end, amount);
                if (parsed.ec != std::errc{} || parsed.ptr != end)
                    throw std::invalid_argument(def.label + " requires a whole number.");
            }
            if ((def.min && amount < *def.min) || (def.max && amount > *def.max))
                throw std::invalid_argument(def.label + " is outside the permitted range.");
            if (def.type == "select" && std::find(def.options.begin(), def.options.end(), value) == def.options.end())
                throw std::invalid_argument("Select an available option.");
        }
        inputs[def.id] = value;
    }
    Json body{{"action", "dashboard"}, {"op", action.download ? "download" : "prepare"},
              {"id", resource.id}, {"command", action.id}, {"inputs", std::move(inputs)}};
    if (body.dump().size() > MaxBody) throw std::invalid_argument("Request exceeds 2048 bytes.");
    return body;
}

} // namespace AegisDashboard::Infrastructure
