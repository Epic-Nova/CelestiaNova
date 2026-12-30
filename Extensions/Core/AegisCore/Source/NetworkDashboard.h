#pragma once

#include "ExtensionSpecific/IAegisOperatorSession.h"
#include <json.hpp>
#include <map>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

namespace AegisDashboard {

using Json = nlohmann::json;
enum class Publisher { Auth, Cdn };

struct Parameter {
    std::string name, type, location, description;
    bool required = false;
};

struct Endpoint {
    std::string operation, method, path;
    std::vector<Parameter> parameters;
    bool authenticationRequired = false;
};

struct Field {
    std::string label, widget;
    std::vector<std::pair<std::string, Json>> options;
};

struct Action {
    std::string operation, label, kind, resultPath;
    std::vector<std::pair<std::string, std::string>> columns;
    std::map<std::string, std::string> bindings;
    std::map<std::string, Field> fields;
};

struct Section {
    std::string id, label;
    std::vector<Action> actions;
};

inline constexpr char OperationHeader[] = "X-Epic-Nova-Auth-Operation";
inline constexpr char DiscoveryPath[] = "/api/auth/v1/discovery/endpoints";
inline constexpr std::size_t ResponseLimit = 256 * 1024;

Json ParseJson(std::string_view document);
bool IsAccountAccessToken(std::string_view token);
bool VerifiedNetworkAdmin(const Core::SecureHttpsResponse& response, std::string_view bearer);
bool IsOperatorRoute(std::string_view origin, std::string_view url);
std::string SafeText(std::string_view text, std::size_t maxBytes);
std::vector<Section> DecodeDashboard(const Json& schema);
std::optional<Endpoint> DecodeEndpoint(const Json& value, Publisher publisher, const std::string& expected);
const Json* PathValue(const Json& value, std::string_view path);
std::optional<Core::SecureHttpsRequest> BuildRequest(const std::string& origin, const Endpoint& endpoint,
    Publisher publisher, const std::vector<std::optional<Json>>& values, std::string& error);
bool IsJsonType(const Json& value, const std::string& type);
bool IsJsonMediaType(const std::string& value);
bool IsRead(const Endpoint& endpoint);
bool UsesPublishedAuthRoute(const Endpoint& endpoint, Publisher publisher);

} // namespace AegisDashboard
