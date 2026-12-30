#include "NetworkDashboard.h"
#include "DeviceApproval.h"
#include "MeshControlProtocol.h"
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <iterator>

using namespace AegisDashboard;

void Check(bool condition, const char* message) {
    if (!condition) {
        std::cerr << message << '\n';
        std::exit(1);
    }
}

std::string Token(const Json& claims) {
    constexpr char alphabet[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
    unsigned int pending = 0;
    unsigned int bits = 0;
    std::string payload;
    for (const unsigned char byte : claims.dump()) {
        pending = (pending << 8) | byte;
        bits += 8;
        while (bits >= 6) {
            bits -= 6;
            payload += alphabet[(pending >> bits) & 63];
        }
    }
    if (bits) payload += alphabet[(pending << (6 - bits)) & 63];
    return "e30." + payload + ".fixture";
}

int main(int argc, char** argv) {
    const std::string gateway = "https://gateway.example:8443";
    Check(IsOperatorRoute(gateway, gateway + "/api/auth/v1/roles/org.example?q=%2f") &&
          IsOperatorRoute(gateway, gateway + "/api/cdn/v1/items/example%20item"), "Safe gateway route refused");
    for (const auto* suffix : {".other/api/auth/v1/roles", "@other/api/auth/v1/roles", "/api/internal/roles",
                               "/api/cdn/v1/../private", "/api/auth/v1/%2e%2E/secret", "/api/auth/v1/x%2fy",
                               "/api/auth/v1/x%252Fy", "/api/cdn/v1/test#fragment", "/api/auth/v1/a\r\nb"}) {
        Check(!IsOperatorRoute(gateway, gateway + suffix), "Unsafe credential destination accepted");
    }
    const auto loginStart = AegisLogin::DeviceTiming::Clock::time_point{};
    using namespace std::chrono_literals;
    auto loginTiming = AegisLogin::DeviceTiming::Start(loginStart, 10, 3);
    Check(loginTiming && !loginTiming->CanPoll(loginStart + 2s) && loginTiming->CanPoll(loginStart + 3s),
          "Device polling did not respect the server interval");
    Check(loginTiming->Expired(loginStart + 10s) && !loginTiming->CanPoll(loginStart + 10s),
          "An expired device approval could still be polled");
    Check(!AegisLogin::DeviceTiming::Start(loginStart, 10, 0) && !AegisLogin::DeviceTiming::Start(loginStart, 4, 5),
          "Invalid device timing was accepted");
    loginTiming->BackOff(loginStart + 1s, true);
    Check(!loginTiming->CanPoll(loginStart + 8s) && loginTiming->CanPoll(loginStart + 9s),
          "The server slow_down response did not delay polling by five seconds");
    auto retryTiming = AegisLogin::DeviceTiming::Start(loginStart, 600, 5);
    retryTiming->BackOff(loginStart + 5s, false);
    Check(!retryTiming->CanPoll(loginStart + 14s) && retryTiming->CanPoll(loginStart + 15s),
          "A network error did not back off polling");

    const auto published = ParseJson(R"({
        "version": 1, "sections": [{"id":"roles", "label":"Roles", "operations":[
          {"operation":"roles.list", "label":"List roles", "kind":"list", "resultPath":"data",
           "columns":[{"key":"RoleIdentifier","label":"Role"}]},
          {"operation":"roles.update", "label":"Update role", "kind":"update",
           "bindings":{"id":"RoleIdentifier"}, "fields":[{"name":"active","label":"Active","widget":"select",
           "options":[{"label":"Yes","value":true},{"label":"No","value":false}]}]},
          {"operation":"oauth.token", "label":"Disallowed"},
          {"operation":"native-login.device-token", "label":"Disallowed"},
          {"operation":"roles.list", "label":"Duplicate"},
          {"operation":"roles.delete", "label":"\u001b[2J"}
        ]}]
    })");
    const auto sections = DecodeDashboard(published);
    Check(sections.size() == 1 && sections.front().actions.size() == 2, "Invalid/duplicate actions survived projection");
    const auto& actions = sections.front().actions;
    Check(actions[0].resultPath == "data" && actions[0].columns.size() == 1, "Missing list projection");
    Check(actions[1].bindings.at("id") == "RoleIdentifier" && actions[1].fields.at("active").options.size() == 2,
          "Missing record binding or field choices");
    const Json row{{"RoleIdentifier", "example.role"}};
    Check(PathValue(row, "RoleIdentifier") && *PathValue(row, "RoleIdentifier") == "example.role", "Failed lookup");
    Check(!PathValue(row, "__proto__") && !PathValue(row, "RoleIdentifier.missing"), "Unsafe path resolved");
    Check(ParseJson(std::string(30, '[') + std::string(30, ']')).is_discarded(), "Excessive JSON depth accepted");
    Check(ParseJson(std::string(ResponseLimit + 1, ' ')).is_discarded(), "Oversized response accepted");
    Check(SafeText("A\x1b[2JB", 20) == "A[2JB", "Unsafe terminal control survived");

    const auto contract = ParseJson(R"({"operation":"roles.update","method":"PATCH","path":"/api/auth/v1/roles/{id}",
        "authentication":"required","required":[{"name":"id","type":"string","location":"path"},
        {"name":"active","type":"boolean","location":"body"}],
        "optional":[{"name":"reason","type":"string","location":"query"}],"returns":{"content_type":"application/json"}})");
    const auto endpoint = DecodeEndpoint(contract, Publisher::Auth, "roles.update");
    Check(endpoint && endpoint->authenticationRequired && !IsRead(*endpoint), "Valid endpoint was not decoded");
    std::string error;
    const auto request = BuildRequest("https://gateway.example", *endpoint, Publisher::Auth,
                                      {Json("example.role"), Json(false), Json("a+b & c")}, error);
    Check(request && request->url == "https://gateway.example/api/auth/v1/roles/example.role?reason=a%2Bb%20%26%20c" &&
          request->body == R"({"active":false})" && request->headers.at(OperationHeader) == "roles.update", "Typed request did not round trip");
    Check(!BuildRequest("https://gateway.example", *endpoint, Publisher::Auth,
                        {Json("../private"), Json(false), std::nullopt}, error), "Unsafe path value accepted");
    Check(!BuildRequest("https://gateway.example", *endpoint, Publisher::Auth,
                        {Json("example.role"), std::nullopt, std::nullopt}, error), "Required field omitted");
    for (const auto* path : {"https://example.test/api/auth/v1/roles/{id}", "/api/auth/v1/_internal/{id}",
                             "/api/auth/v1/roles/../{id}", "/api/auth/v1/roles/{other}"}) {
        auto changed = contract;
        changed["path"] = path;
        Check(!DecodeEndpoint(changed, Publisher::Auth, "roles.update"), "Unsafe endpoint accepted");
    }
    Check(!DecodeEndpoint(contract, Publisher::Cdn, "roles.update"), "CDN published an unexpected route");
    Check(!DecodeEndpoint(contract, Publisher::Auth, "roles.list"), "Mismatched operation accepted");
    const auto cdnPolicy = DecodeEndpoint(ParseJson(R"({"operation":"cdn.policies.revoke","method":"DELETE",
        "path":"/api/auth/v1/cdn/read-policies","authentication":"required",
        "required":[{"name":"confirm","type":"boolean","location":"body"}],"optional":[],
        "returns":{"content_type":"application/json"}})"), Publisher::Cdn, "cdn.policies.revoke");
    Check(cdnPolicy.has_value(), "Published CDN policy contract was rejected");
    Check(!BuildRequest("https://gateway.example", *cdnPolicy, Publisher::Cdn, {Json(false)}, error),
          "Unconfirmed CDN policy write was accepted");
    const auto revoke = BuildRequest("https://gateway.example", *cdnPolicy, Publisher::Cdn, {Json(true)}, error);
    Check(revoke && revoke->headers.at(OperationHeader) == "cdn.policies.revoke", "CDN policy route binding is missing");

    const auto account = std::string("123e4567-e89b-12d3-a456-426614174000");
    Json claims{{"sub", {"authenticatable_id:" + account, "account_id:" + account}},
                {"token_use", "operator_account"}, {"client_id", "celestia-native"}, {"aud", {"com.epicnova.operator"}},
                {"Scopes", {"operator.network.access"}}};
    Check(IsAccountAccessToken(Token(claims)), "Account access classification failed");
    auto administrator = claims;
    administrator["jti"] = "bound-operator-session";
    administrator["Roles"] = Json::array({"com.epicnova.roles.network-administrator"});
    const auto bearer = Token(administrator);
    auto atLimit = bearer;
    atLimit.resize(7793, 'x');
    Check(IsAccountAccessToken(atLimit), "Gateway-sized token was rejected");
    Check(!IsAccountAccessToken(atLimit + "x"), "Oversized stored token was accepted");
    const auto validated = [](const Json& payload) {
        return Core::SecureHttpsResponse{true, 200, Json{{"valid", true}, {"payload", payload}}.dump(),
            {}, "application/json", "authentication.validate"};
    };
    Check(VerifiedNetworkAdmin(validated(administrator), bearer), "Current server role not accepted");
    for (const auto* key : {"sub", "client_id", "aud", "Scopes", "token_use", "jti", "Roles"}) {
        auto missing = administrator;
        missing.erase(key);
        Check(!VerifiedNetworkAdmin(validated(missing), bearer), "Missing validation claim accepted");
    }
    auto revoked = administrator;
    revoked["Roles"] = Json::array({"com.epicnova.roles.admin"});
    Check(!VerifiedNetworkAdmin(validated(revoked), bearer), "Cached JWT role survived server revocation");
    auto other = administrator;
    other["jti"] = "other-operator-session";
    Check(!VerifiedNetworkAdmin(validated(other), bearer), "Validation for a different bearer accepted");
    auto denial = validated(administrator);
    denial.statusCode = 403;
    Check(!VerifiedNetworkAdmin(denial, bearer), "Server denial ignored");
    denial = validated(administrator);
    denial.publishedOperation.clear();
    Check(!VerifiedNetworkAdmin(denial, bearer), "Unbound Gateway response accepted");
    denial = validated(administrator);
    denial.body.insert(denial.body.find("\"Roles\""), "\"Roles\":[],");
    Check(!VerifiedNetworkAdmin(denial, bearer), "Duplicate role claim accepted");
    auto wrongAudience = claims;
    wrongAudience["aud"] = Json::array({"com.epicnova.cdn"});
    Check(!IsAccountAccessToken(Token(wrongAudience)), "Unrelated account audience accepted");
    auto wrongScope = claims;
    wrongScope["Scopes"] = Json::array({"mesh.remote.execute"});
    Check(!IsAccountAccessToken(Token(wrongScope)), "Unrelated account scope accepted");
    auto ordinary = claims;
    ordinary.erase("token_use");
    Check(!IsAccountAccessToken(Token(ordinary)), "Unclassified account credential accepted");
    claims["token_use"] = "workload";
    Check(!IsAccountAccessToken(Token(claims)), "Workload credential accepted");
    claims["token_use"] = "portal_account";
    Check(!IsAccountAccessToken(Token(claims)), "Confidential Portal credential accepted");
    Check(!IsAccountAccessToken(Token(Json{{"sub", {"authenticatable_id:" + account, "client_id:fixture"}}})),
          "Device credential without an Account claim was accepted");

    const auto inventory = ParseJson(R"({"schema_version":1,"deployment":"testing","environment":"development",
        "term":2,"targets":[{"id":"blue","service":"auth-api","state":"ready","health":"healthy",
        "actions":["offline","weight"],"instance_revision":3,"weight":100}]})");
    const auto list = Traffic::ReadInventory(inventory);
    auto change = list.targets.at(0).change;
    change.operation = "weight";
    change.weight = 20;
    Check(change.term == 2 && change.revision == 3 && list.targets[0].actions.count("weight"), "Mesh list changed");
    for (const auto* key : {"id", "service", "state", "health", "weight", "instance_revision", "actions"}) {
        auto malformed = inventory;
        malformed["targets"][0][key] = key == std::string("actions") ? Json::array({"exec"}) : Json("malicious\n");
        bool rejected = false;
        try { Traffic::ReadInventory(malformed); } catch (...) { rejected = true; }
        Check(rejected, "Unsafe Mesh response admitted");
    }
    const auto ticket = std::string(43, 'X');
    auto preview = ParseJson(R"({"schema_version":1,"deployment":"testing","environment":"development","term":2,
        "proposal":{"action":"prepare","operation":"weight","weight":20,"service":"auth-api","id":"blue",
                    "term":2,"instance_revision":3},"expires_in":30})");
    preview["ticket"] = ticket;
    Check(Traffic::Ticket(preview, list, change) == ticket, "Valid Mesh review refused");
    for (const auto* key : {"action", "operation", "weight", "id", "term", "instance_revision", "service"}) {
        auto stale = preview;
        stale["proposal"][key] = "changed";
        Check(Traffic::Ticket(stale, list, change).empty(), "Mesh approval was not bound to exact operation");
    }
    auto receipt = ParseJson(R"({"schema_version":1,"deployment":"testing","environment":"development","term":2,
        "applied":"weight","weight":20,"state":"ready","service":"auth-api","id":"blue","instance_revision":6})");
    Check(Traffic::Applied(receipt, list, change), "Valid Mesh receipt refused");
    receipt["term"] = 3;
    Check(!Traffic::Applied(receipt, list, change), "Wrong election term admitted");
    receipt["term"] = 2;
    receipt["instance_revision"] = 3;
    Check(!Traffic::Applied(receipt, list, change), "Stale Mesh receipt admitted");

    if (argc == 2) {
        std::ifstream fixture(argv[1]);
        const std::string input((std::istreambuf_iterator<char>(fixture)), {});
        const auto publication = ParseJson(input);
        Check(publication.is_object(), "Auth publication fixture is invalid");
        const auto publishedSections = DecodeDashboard(publication.at("dashboard"));
        Check(publishedSections.size() == publication.at("dashboard").at("sections").size(),
              "The native client rejected a published Auth section");
        std::size_t decodedActions = 0;
        for (const auto& section : publishedSections) {
            for (const auto& action : section.actions) {
                Check(DecodeEndpoint(publication.at("operations").at(action.operation), Publisher::Auth,
                                     action.operation).has_value(), action.operation.c_str());
                ++decodedActions;
            }
        }
        std::cout << publishedSections.size() << " published Auth sections and " << decodedActions << " operations decoded\n";
    }
}
