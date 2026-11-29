#include "../Source/LocalContainerClient.h"
#include "Utils/LocalAgentEndpointPolicy.h"
#include <iostream>
#include <stdexcept>

int main() {
    unsigned checks = 0;
    const auto check = [&](bool condition) { ++checks; if (!condition) throw std::runtime_error("local client contract check failed: " + std::to_string(checks)); };
    using namespace MeshCore::LocalContainer;
    const auto target = Targets().front();
    nlohmann::json identity = {{"schema_version",1},{"service","celestianova-agent"},{"instance_id",target.id},
        {"audience",target.audience},{"capabilities",{"instance.status","process.restart"}},
        {"allowed_actions",nlohmann::json::array({{{"id","restart-php"},{"scope","celestia.remote.restart"},{"program","php"}}})}};
    Identity output;
    check(ParseIdentity(identity.dump(), target, output));
    check(output.actions.size() == 1 && output.actions.front() == "restart-php");
    for (const auto* key : {"service","instance_id","audience"}) {
        auto wrong = identity; wrong[key] = "other";
        check(!ParseIdentity(wrong.dump(), target, output));
    }
    auto wrong = identity; wrong["schema_version"] = 2; check(!ParseIdentity(wrong.dump(),target,output));
    wrong = identity; wrong["allowed_actions"][0]["id"] = "execute-shell"; check(!ParseIdentity(wrong.dump(),target,output));
    wrong = identity; wrong["allowed_actions"][0]["scope"] = "admin"; check(!ParseIdentity(wrong.dump(),target,output));
    wrong = identity; wrong["capabilities"] = {"credential\nleak"}; check(!ParseIdentity(wrong.dump(),target,output));
    wrong = identity; wrong["allowed_actions"] = nlohmann::json::array(); check(ParseIdentity(wrong.dump(),target,output) && output.actions.empty());
    check(!ParseIdentity("not JSON",target,output));
    std::string status;
    auto fullStatus = identity;
    fullStatus["metrics"] = {{"agent_uptime_seconds",12},{"agent_rss_kib",500}};
    fullStatus["last_action"] = {{"state","queued"}};
    fullStatus["processes"] = nlohmann::json::array({{{"name","php"},{"state","RUNNING"}},{{"name","secret-process"},{"state","sensitive"}}});
    bool actionPending = false;
    check(ParseStatus(fullStatus.dump(),target,status,&actionPending));
    check(actionPending);
    check(status.find("queued") != std::string::npos && status.find("500") != std::string::npos);
    check(!ParseStatus("{\"instance_id\":\"other\"}",target,status));
    check(status.find("php: RUNNING") != std::string::npos && status.find("secret-process") == std::string::npos);
    wrong = fullStatus; wrong["audience"] = "other"; check(!ParseStatus(wrong.dump(),target,status));
    check(!ParseStatus(nlohmann::json{{"instance_id",target.id}}.dump(),target,status));
    fullStatus["last_action"]["state"] = "completed";
    check(ParseStatus(fullStatus.dump(),target,status,&actionPending) && !actionPending);
    fullStatus["last_action"]["state"] = "running";
    check(ParseStatus(fullStatus.dump(),target,status,&actionPending) && actionPending);
    fullStatus["last_action"]["state"] = "failed";
    check(ParseStatus(fullStatus.dump(),target,status,&actionPending) && !actionPending);
    const std::string config = "http://127.0.0.1:9181,http://127.0.0.1:9182";
    const auto allows = [&](const std::string& value, bool enabled = true) { return Core::LocalAgentEndpointPolicy::Allows(value,config,enabled); };
    check(allows(target.endpoint + "/api/v1/instance"));
    check(allows("http://127.0.0.1:9182/api/v1/status"));
    check(!allows(target.endpoint + "/api/v1/status",false));
    for (const auto* url : {"http://127.0.0.1:91810/api/v1/instance", "http://evil.example:9181/api/v1/instance",
        "http://127.0.0.1:9181@evil.example/api/v1/instance", "http://127.0.0.1:9181/other",
        "http://127.0.0.1:9181/api/v1/../oauth/token", "http://127.0.0.1:9181/api/v1/%2e%2e/token",
        "http://127.0.0.1:9181/api/v1/status#fragment", "http://127.0.0.1:9181/api/v1/status?target=evil",
        "http://127.0.0.1:8000/api/v1/instance"}) check(!allows(url));
    check(!Core::LocalAgentEndpointPolicy::Allows(target.endpoint + "/api/v1/instance", "", true));
    std::cout << checks << " local client and endpoint-policy checks passed\n";
}
