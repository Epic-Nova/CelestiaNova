#pragma once

#include "json.hpp"

#include <algorithm>
#include <filesystem>
#include <fstream>
#include <initializer_list>
#include <set>
#include <stdexcept>
#include <string>
#include <string_view>

namespace Core::PublicApiCatalog {

using Json = nlohmann::json;
inline constexpr std::size_t MaximumBytes = 64 * 1024;
inline constexpr std::size_t MaximumServices = 32;
inline constexpr std::size_t MaximumEndpoints = 32;
inline constexpr std::size_t MaximumFields = 24;
inline constexpr std::string_view DefaultEnvironment = "production";
inline constexpr std::string_view DefaultDeployment = "release";

class InvalidCatalog : public std::runtime_error {
public:
    InvalidCatalog() : std::runtime_error("Invalid public API catalog metadata.") {}
};

inline bool IsOneOf(std::string_view value, std::initializer_list<std::string_view> choices) {
    return std::find(choices.begin(), choices.end(), value) != choices.end();
}

inline bool IsEnvironment(std::string_view value) {
    return IsOneOf(value, {"production", "staging", "development"});
}

inline bool IsDeployment(std::string_view value) {
    return IsOneOf(value, {"release", "beta", "alpha", "testing"});
}

inline bool IsDeploymentOrigin(const std::string& url, std::string_view instance, std::string_view environment,
                               std::string_view deployment) {
    if (!IsEnvironment(environment) || !IsDeployment(deployment)) return false;
    const auto sandbox = environment == "production" ? "yukichans-empire" :
        environment == "staging" ? "akiras-harbor" : "sakuras-playtime";
    const auto release = deployment == "release" ? "hikarukuns-path" : deployment == "beta" ? "satoshis-venture" :
        deployment == "alpha" ? "akitos-genesis" : "satorus-laboratory";
    constexpr std::string_view scheme = "https://";
    constexpr std::string_view domain = ".epicnova.net";
    if (url.size() > 240 || url.compare(0, scheme.size(), scheme) != 0) return false;
    const std::string_view host(url.data() + scheme.size(), url.size() - scheme.size());
    if (host.size() <= domain.size() || host.substr(host.size() - domain.size()) != domain) return false;
    const auto first = host.find('.');
    const auto branch = std::string(".") + release + "." + sandbox + ".";
    if (first == std::string::npos || host.substr(0, first) != instance ||
        host.size() <= first + branch.size() + domain.size() || host.substr(first, branch.size()) != branch) return false;
    auto labels = host;
    while (!labels.empty()) {
        const auto dot = labels.find('.');
        const auto label = labels.substr(0, dot);
        if (label.empty() || label.size() > 63 || label.front() == '-' || label.back() == '-' ||
            std::any_of(label.begin(), label.end(), [](char c) {
                return !(c >= 'a' && c <= 'z') && !(c >= '0' && c <= '9') && c != '-';
            })) return false;
        if (dot == std::string_view::npos) break;
        labels.remove_prefix(dot + 1);
    }
    return true;
}

inline bool IsWebsiteOrigin(std::string_view url, std::string_view environment) {
    if (url.size() > 240) return false;
    constexpr std::string_view secure = "https://";
    constexpr std::string_view loopback = "http://127.0.0.1:";
    const auto local = environment == "development" && url.substr(0, loopback.size()) == loopback;
    if (!local && url.substr(0, secure.size()) != secure) return false;
    url.remove_prefix(local ? loopback.size() : secure.size());
    const auto separator = local ? 0 : url.find(':');
    if (separator != std::string_view::npos) {
        const auto port = url.substr(local ? 0 : separator + 1);
        if (port.empty() || port.size() > 5) return false;
        unsigned number = 0;
        for (const auto c : port) {
            if (c < '0' || c > '9') return false;
            number = number * 10 + static_cast<unsigned>(c - '0');
        }
        if (number == 0 || number > 65535) return false;
    }
    if (local) return true;
    auto labels = url.substr(0, separator);
    if (labels.empty() || labels.back() == '.' || labels.find('.') == std::string_view::npos) return false;
    while (!labels.empty()) {
        const auto dot = labels.find('.');
        const auto label = labels.substr(0, dot);
        if (label.empty() || label.size() > 63 || label.front() == '-' || label.back() == '-' ||
            std::any_of(label.begin(), label.end(), [](char c) {
                return !(c >= 'a' && c <= 'z') && !(c >= '0' && c <= '9') && c != '-';
            })) return false;
        if (dot == std::string_view::npos) break;
        labels.remove_prefix(dot + 1);
    }
    return true;
}

inline Json Parse(std::string_view body) {
    if (body.empty() || body.size() > MaximumBytes) throw InvalidCatalog();
    const auto bounded = [](int depth, Json::parse_event_t, Json&) {
        if (depth > 12) throw InvalidCatalog();
        return true;
    };
    auto result = Json::parse(body, bounded, false);
    if (!result.is_object()) throw InvalidCatalog();
    return result;
}

inline const std::string& Text(const Json& value, std::size_t limit) {
    if (!value.is_string()) throw InvalidCatalog();
    const auto& text = value.get_ref<const std::string&>();
    if (text.empty() || text.size() > limit ||
        std::any_of(text.begin(), text.end(), [](unsigned char c) { return c < 32 || c == 127; }) ||
        text.find("://") != std::string::npos) throw InvalidCatalog();
    return text;
}

inline bool IsLetterOrDigit(char c) {
    return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9');
}

inline const std::string& Identifier(const Json& value) {
    const auto& text = Text(value, 64);
    if (!IsLetterOrDigit(text.front()) || std::any_of(text.begin(), text.end(), [](char c) {
        return !IsLetterOrDigit(c) && c != '.' && c != '_' && c != '-';
    })) throw InvalidCatalog();
    return text;
}

inline const std::string& Path(const Json& value) {
    const auto& path = Text(value, 192);
    if (path.front() != '/' || path.find("//") != std::string::npos ||
        path.find("/.") != std::string::npos || std::any_of(path.begin(), path.end(), [](char c) {
            return !(IsLetterOrDigit(c) || c == '/' || c == '-' || c == '_' || c == '.' ||
                c == '{' || c == '}');
        })) throw InvalidCatalog();
    return path;
}

inline const std::string& ValueType(const Json& value) {
    const auto& text = Text(value, 16);
    if (!IsOneOf(text, {"object", "array", "string", "integer", "number", "boolean", "null"})) {
        throw InvalidCatalog();
    }
    return text;
}

inline Json Fields(const Json& input, bool parameters) {
    if (!input.is_array() || input.size() > MaximumFields) throw InvalidCatalog();
    auto result = Json::array();
    for (const auto& field : input) {
        Json output{{"name", Identifier(field.at("name"))}, {"type", ValueType(field.at("type"))},
                    {"description", Text(field.at("description"), 240)}};
        if (parameters) {
            const auto& location = Text(field.at("location"), 5);
            if (!IsOneOf(location, {"path", "query", "body"})) throw InvalidCatalog();
            output["location"] = location;
        }
        result.push_back(std::move(output));
    }
    return result;
}

inline Json Endpoint(const Json& input) {
    const auto& method = Text(input.at("method"), 7);
    if (!IsOneOf(method, {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})) throw InvalidCatalog();
    const auto& returns = input.at("returns");
    const auto& contentType = Text(returns.at("content_type"), 40);
    if (!IsOneOf(contentType, {"application/json", "application/jose", "application/problem+json", "text/plain"})) {
        throw InvalidCatalog();
    }
    Json output{
        {"operation", Identifier(input.at("operation"))}, {"method", method}, {"path", Path(input.at("path"))},
        {"description", Text(input.at("description"), 240)}, {"required", Fields(input.at("required"), true)},
        {"optional", Fields(input.at("optional"), true)},
        {"returns", {{"type", ValueType(returns.at("type"))}, {"content_type", contentType}}},
    };
    if (returns.contains("fields")) output["returns"]["fields"] = Fields(returns.at("fields"), false);
    if (input.contains("authentication")) {
        const auto& authentication = Text(input.at("authentication"), 8);
        if (!IsOneOf(authentication, {"none", "required"})) throw InvalidCatalog();
        output["authentication"] = authentication;
    }
    return output;
}

inline Json Service(const Json& input, std::string_view environment, std::string_view deployment) {
    const auto& publishingEnvironment = Text(input.at("environment"), 16);
    const auto& publishingDeployment = Text(input.at("deployment"), 16);
    if (!IsEnvironment(publishingEnvironment) || !IsDeployment(publishingDeployment)) throw InvalidCatalog();
    if (publishingEnvironment != environment || publishingDeployment != deployment) return nullptr;
    const auto& health = Text(input.at("health"), 9);
    if (!IsOneOf(health, {"healthy", "degraded", "unhealthy", "unknown"})) throw InvalidCatalog();
    const auto& definitions = input.at("endpoints");
    if (!definitions.is_array() || definitions.size() > MaximumEndpoints) throw InvalidCatalog();
    Json result{{"id", Identifier(input.at("id"))}, {"name", Text(input.at("name"), 96)}, {"health", health},
                {"environment", publishingEnvironment}, {"deployment", publishingDeployment},
                {"endpoints", Json::array()}};
    if (input.contains("version")) result["version"] = Identifier(input.at("version"));
    if (input.contains("portal")) {
        const auto& portal = input.at("portal");
        if (!portal.is_object()) throw InvalidCatalog();
        result["portal"] = {{"label", Text(portal.at("label"), 80)}};
    }
    if (input.contains("observed_at")) {
        const auto& at = Text(input.at("observed_at"), 32);
        if (std::any_of(at.begin(), at.end(), [](char c) {
            return !(c >= '0' && c <= '9') && c != '-' && c != ':' && c != '+' && c != '.' && c != 'T' && c != 'Z';
        })) throw InvalidCatalog();
        result["observed_at"] = at;
    }
    if (input.contains("layer")) {
        const auto& layer = Text(input.at("layer"), 16);
        if (!IsOneOf(layer, {"edge", "ingress", "control", "data", "artifacts"})) throw InvalidCatalog();
        result["layer"] = layer;
    }
    if (input.contains("dependencies")) {
        const auto& dependencies = input.at("dependencies");
        if (!dependencies.is_array() || dependencies.size() > MaximumServices) throw InvalidCatalog();
        result["dependencies"] = Json::array();
        for (const auto& dependency : dependencies) result["dependencies"].push_back(Identifier(dependency));
    }
    std::set<std::string> operations;
    for (const auto& endpoint : definitions) {
        auto record = Endpoint(endpoint);
        if (!operations.insert(record.at("operation").get<std::string>()).second) throw InvalidCatalog();
        result["endpoints"].push_back(std::move(record));
    }
    return result;
}

inline Json Envelope() {
    return {{"schema_version", 1}, {"data", {{"services", Json::array()}}}};
}

inline Json Instances(const Json& input, const std::set<std::string>& services, const std::set<std::string>& websites,
                      std::string_view environment, std::string_view deployment) {
    if (!input.is_array() || input.size() > 128) throw InvalidCatalog();
    auto instances = Json::array();
    std::set<std::pair<std::string, std::string>> ids;
    for (const auto& item : input) {
        const auto& service = Identifier(item.at("service"));
        if (services.count(service) == 0) continue;
        const auto& id = Identifier(item.at("id"));
        if (!ids.emplace(service, id).second) throw InvalidCatalog();
        const auto& health = Text(item.at("health"), 9);
        if (!IsOneOf(health, {"healthy", "degraded", "unhealthy", "unknown"})) throw InvalidCatalog();
        Json instance{{"service", service}, {"id", id}, {"name", Text(item.at("name"), 96)},
                      {"host_id", Identifier(item.at("host_id"))}, {"health", health}};
        if (item.contains("version")) instance["version"] = Identifier(item.at("version"));
        if (item.contains("public_origin")) {
            const auto& url = item.at("public_origin").get_ref<const std::string&>();
            if (websites.count(service) != 0 ? IsWebsiteOrigin(url, environment)
                                             : IsDeploymentOrigin(url, id, environment, deployment)) {
                instance["public_origin"] = url;
            }
        }
        instances.push_back(std::move(instance));
    }
    return instances;
}

inline Json Sanitize(const Json& input, std::string_view environment = DefaultEnvironment,
                     std::string_view deployment = DefaultDeployment) {
    if (!input.at("schema_version").is_number_integer() || input.at("schema_version") != 1) throw InvalidCatalog();
    const auto& services = input.at("data").at("services");
    if (!services.is_array() || services.size() > MaximumServices) throw InvalidCatalog();
    auto result = Envelope();
    auto& published = result["data"]["services"];
    std::set<std::string> ids;
    std::set<std::string> websites;
    for (const auto& service : services) {
        auto record = Service(service, environment, deployment);
        if (record.is_null()) continue;
        if (!ids.insert(record.at("id").get<std::string>()).second) throw InvalidCatalog();
        if (record.value("layer", "") == "edge" && record.at("id").get_ref<const std::string&>().compare(0, 8, "website-") == 0) {
            websites.insert(record.at("id").get<std::string>());
        }
        published.push_back(std::move(record));
    }
    for (auto& service : published) {
        if (!service.contains("dependencies")) continue;
        auto& dependencies = service["dependencies"];
        dependencies.erase(std::remove_if(dependencies.begin(), dependencies.end(), [&](const Json& item) {
            return ids.count(item.get_ref<const std::string&>()) == 0 || item == service["id"];
        }), dependencies.end());
    }
    if (input.at("data").contains("instances")) {
        result["data"]["instances"] = Instances(input.at("data").at("instances"), ids, websites, environment, deployment);
    }
    if (result.dump().size() > MaximumBytes) throw InvalidCatalog();
    return result;
}

// Module descriptors are installation-owned data. A declaration opts the loaded module into public discovery.
inline Json ReadDescriptor(const std::filesystem::path& path) {
    std::error_code error;
    const auto size = std::filesystem::file_size(path, error);
    if (error || size == 0 || size > MaximumBytes) return nullptr;
    std::ifstream file(path, std::ios::binary);
    if (!file) return nullptr;
    std::string bytes(static_cast<std::size_t>(size), '\0');
    if (!file.read(bytes.data(), static_cast<std::streamsize>(bytes.size())) ||
        file.peek() != std::char_traits<char>::eof()) return nullptr;
    return Parse(bytes);
}

inline Json Declaration(const Json& descriptor) {
    const auto optional = descriptor.find("optional");
    if (optional == descriptor.end() || !optional->is_object() || !optional->contains("publicApi")) return nullptr;
    return optional->at("publicApi");
}

inline Json RegisterDeclaration(Json declaration, std::string_view id, std::string_view name,
                                std::string_view version, std::string_view health, std::string_view observedAt = {}) {
    if (declaration.is_null()) return nullptr;
    if (!declaration.is_object()) throw InvalidCatalog();
    declaration["id"] = id;
    declaration["name"] = name;
    declaration["health"] = health;
    declaration.erase("version");
    declaration.erase("observed_at");
    if (!version.empty()) declaration["version"] = version;
    if (!observedAt.empty()) declaration["observed_at"] = observedAt;
    return Service(declaration, DefaultEnvironment, DefaultDeployment);
}

} // namespace Core::PublicApiCatalog
