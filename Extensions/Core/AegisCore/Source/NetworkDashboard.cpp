#include "NetworkDashboard.h"
#include "NovaIdDeviceProtocol.h"

#include <algorithm>
#include <array>
#include <regex>
#include <set>
#include <stdexcept>

namespace AegisDashboard {
namespace {

const std::regex OperationPattern(R"([a-z][a-z0-9-]{0,31}(\.[a-z][a-z0-9-]{0,31}){1,4})");
const std::regex SectionPattern(R"([a-z][a-z0-9-]{0,39})");
const std::regex ParameterPattern(R"([A-Za-z][A-Za-z0-9_]{0,63})");
const std::regex DataPartPattern(R"([A-Za-z0-9_][A-Za-z0-9_-]{0,63})");
const std::regex RoutePartPattern(R"([A-Za-z0-9_-]+)");
const std::regex PlaceholderPattern(R"(\{([A-Za-z][A-Za-z0-9_]{0,63})\})");

bool SafeKey(const std::string& key) {
    return key != "__proto__" && key != "_method" && key != "prototype" && key != "constructor";
}

std::vector<std::string> Split(std::string_view value, char delimiter) {
    std::vector<std::string> parts;
    do {
        const auto end = value.find(delimiter);
        parts.emplace_back(value.substr(0, end));
        if (end == std::string_view::npos) break;
        value.remove_prefix(end + 1);
    } while (true);
    return parts;
}

bool DataPath(const std::string& path) {
    if (path.empty() || path.size() > 180) return false;
    const auto parts = Split(path, '.');
    return std::all_of(parts.begin(), parts.end(), [](const auto& part) {
        return SafeKey(part) && std::regex_match(part, DataPartPattern);
    });
}

const Json& Member(const Json& object, const char* key) {
    static const Json missing;
    const auto item = object.find(key);
    return item == object.end() ? missing : *item;
}

std::string String(const Json& object, const char* key) {
    const auto& result = Member(object, key);
    return result.is_string() ? result.get<std::string>() : std::string{};
}

bool BoundedArray(const Json& value, std::size_t size) {
    return value.is_array() && value.size() <= size;
}

bool Label(const std::string& label) {
    return !label.empty() && SafeText(label, 160) == label;
}

bool AuthOperation(const std::string& id) {
    for (const auto* prefix : {"server-login.", "oauth.", "native-login.", "authentication.challenges.", "authentication.password-recovery."}) {
        if (id.rfind(prefix, 0) == 0) return false;
    }
    return id != "authentication.exchange" && id != "authentication.login" &&
           id != "authentication.refresh" && id != "authentication.logout";
}

bool CdnOperation(const Endpoint& endpoint) {
    const auto& id = endpoint.operation;
    const auto& path = endpoint.path;
    const auto& method = endpoint.method;
    return (id == "cdn.assets.list" && path == "/api/cdn/v1/assets" && method == "GET") ||
           (id == "cdn.assets.browse" && path == "/api/cdn/v1/browse" && method == "GET") ||
           (id == "cdn.resolve" && path == "/api/cdn/v1/resolve" && method == "POST") ||
           (endpoint.authenticationRequired && path == "/api/auth/v1/cdn/read-policies" &&
            ((id == "cdn.policies.show" && method == "GET") ||
             (id == "cdn.policies.update" && method == "PUT") ||
             (id == "cdn.policies.revoke" && method == "DELETE")));
}

bool ScalarType(const std::string& type) {
    return type == "string" || type == "integer" || type == "number" || type == "boolean";
}

std::string Encode(const std::string& value) {
    constexpr char hex[] = "0123456789ABCDEF";
    std::string encoded;
    for (const unsigned char byte : value) {
        if ((byte >= 'a' && byte <= 'z') || (byte >= 'A' && byte <= 'Z') ||
            (byte >= '0' && byte <= '9') || byte == '-' || byte == '_' || byte == '.' || byte == '~') {
            encoded += static_cast<char>(byte);
        } else {
            encoded += '%';
            encoded += hex[byte >> 4];
            encoded += hex[byte & 15];
        }
    }
    return encoded;
}

} // namespace

Json ParseJson(std::string_view document) {
    if (document.size() > ResponseLimit) return Json(Json::value_t::discarded);
    try {
        std::array<std::set<std::string>, 26> keys;
        return Json::parse(document, [&](int depth, Json::parse_event_t event, Json& item) {
            if (depth > 24) throw std::runtime_error("JSON is too deep");
            if (event == Json::parse_event_t::object_start) keys[depth + 1].clear();
            if (event == Json::parse_event_t::key && !keys[depth].insert(item.get<std::string>()).second)
                throw std::runtime_error("Duplicate JSON member");
            return true;
        });
    } catch (const std::exception&) {
        return Json(Json::value_t::discarded);
    }
}

static Json TokenClaims(std::string_view token) {
    constexpr std::string_view alphabet =
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
    if (token.size() > AegisLogin::OperatorTokenLimit || token.find_first_not_of(
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_.") != std::string_view::npos) return false;
    const auto first = token.find('.');
    const auto last = token.rfind('.');
    if (first == std::string_view::npos || first == 0 || last <= first + 1 || last + 1 == token.size() ||
        token.find('.', first + 1) != last || (last - first - 1) % 4 == 1) return false;
    std::string payload;
    unsigned int pending = 0;
    unsigned int bits = 0;
    for (char symbol : token.substr(first + 1, last - first - 1)) {
        pending = (pending << 6) | static_cast<unsigned int>(alphabet.find(symbol));
        bits += 6;
        if (bits >= 8) {
            bits -= 8;
            payload.push_back(static_cast<char>((pending >> bits) & 0xff));
        }
    }
    return ParseJson(payload);
}

// Only classifies a credential returned by the configured Auth API. The
// downstream service verifies the signature, Account and current privileges.
bool IsAccountAccessToken(std::string_view token) {
    const auto claims = TokenClaims(token);
    if (!claims.is_object()) return false;
    if (Member(claims, "token_use") != "operator_account" || Member(claims, "client_id") != "celestia-native" ||
        Member(claims, "aud") != Json::array({"com.epicnova.operator"}) ||
        Member(claims, "Scopes") != Json::array({"operator.network.access"})) return false;
    const auto& subject = Member(claims, "sub");
    if (!BoundedArray(subject, 8)) return false;
    constexpr std::string_view accountPrefix = "account_id:";
    constexpr std::string_view identityPrefix = "authenticatable_id:";
    std::string account;
    std::string identity;
    for (const auto& claim : subject) {
        if (!claim.is_string()) return false;
        const auto& value = claim.get_ref<const std::string&>();
        if (value.rfind(accountPrefix, 0) == 0) {
            if (!account.empty()) return false;
            account = value.substr(accountPrefix.size());
        } else if (value.rfind(identityPrefix, 0) == 0) {
            if (!identity.empty()) return false;
            identity = value.substr(identityPrefix.size());
        }
    }
    static const std::regex identifier(R"([0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})");
    return account == identity && std::regex_match(account, identifier);
}

bool VerifiedNetworkAdmin(const Core::SecureHttpsResponse& response, std::string_view bearer) {
    if (!response.transportSucceeded || response.statusCode != 200 ||
        response.publishedOperation != "authentication.validate" || !IsJsonMediaType(response.contentType) ||
        response.body.size() > ResponseLimit || !IsAccountAccessToken(bearer)) return false;
    const auto token = TokenClaims(bearer);
    const auto reply = ParseJson(response.body);
    const auto& verified = Member(reply, "payload");
    if (Member(reply, "valid") != true || !verified.is_object() || String(token, "jti").empty()) return false;
    for (const auto* key : {"jti", "sub", "client_id", "token_use", "aud", "Scopes"}) {
        if (Member(token, key) != Member(verified, key)) return false;
    }
    // The Auth API intersects the issued roles with current membership.
    // The embedded Roles field in the bearer never grants access here.
    const auto& roles = Member(verified, "Roles");
    return roles.is_array() && std::find(roles.begin(), roles.end(),
        "com.epicnova.roles.network-administrator") != roles.end();
}

std::string SafeText(std::string_view text, std::size_t maxBytes) {
    std::string result;
    for (std::size_t i = 0; i < text.size() && i < maxBytes;) {
        const auto first = static_cast<unsigned char>(text[i]);
        const std::size_t width = first < 0x80 ? 1 : first < 0xe0 ? 2 : first < 0xf0 ? 3 : 4;
        if (width > text.size() - i || width > maxBytes - i) break;
        unsigned int codepoint = first & (0xffU >> (width == 1 ? 0 : width + 1));
        for (std::size_t index = 1; index < width; ++index) {
            codepoint = (codepoint << 6) | (static_cast<unsigned char>(text[i + index]) & 0x3f);
        }
        if (codepoint >= 0x20 && !(codepoint >= 0x7f && codepoint <= 0x9f) &&
            codepoint != 0xad && codepoint != 0x61c && codepoint != 0xfeff &&
            !(codepoint >= 0x200b && codepoint <= 0x200f) &&
            !(codepoint >= 0x2028 && codepoint <= 0x202e) &&
            !(codepoint >= 0x2060 && codepoint <= 0x206f)) result.append(text.substr(i, width));
        i += width;
    }
    return result;
}

std::vector<Section> DecodeDashboard(const Json& schema) {
    std::vector<Section> sections;
    const auto& entries = Member(schema, "sections");
    if (Member(schema, "version") != 1 || !BoundedArray(entries, 16)) return sections;
    std::set<std::string> sectionIds;
    for (const auto& entry : entries) {
        Section section;
        section.id = String(entry, "id");
        section.label = String(entry, "label");
        const auto& operations = Member(entry, "operations");
        if (!std::regex_match(section.id, SectionPattern) || !Label(section.label) ||
            !BoundedArray(operations, 24) || sectionIds.count(section.id)) continue;
        std::set<std::string> actionIds;
        for (const auto& operation : operations) {
            Action action;
            action.operation = String(operation, "operation");
            action.label = String(operation, "label");
            if (!std::regex_match(action.operation, OperationPattern) || !AuthOperation(action.operation) ||
                !Label(action.label) || actionIds.count(action.operation)) continue;
            const auto kind = String(operation, "kind");
            if (kind == "list" || kind == "detail" || kind == "create" || kind == "update" ||
                kind == "remove" || kind == "action") action.kind = kind;
            const auto path = String(operation, "resultPath");
            if (DataPath(path)) action.resultPath = path;
            const auto& columns = Member(operation, "columns");
            if (BoundedArray(columns, 12)) {
                for (const auto& column : columns) {
                    const auto key = String(column, "key");
                    const auto label = String(column, "label");
                    if (DataPath(key) && Label(label)) action.columns.emplace_back(key, label);
                }
            }
            const auto& bindings = Member(operation, "bindings");
            if (operation.contains("bindings")) {
                if (!bindings.is_object() || bindings.empty() || bindings.size() > 16) continue;
                for (auto binding = bindings.begin(); binding != bindings.end(); ++binding) {
                    if (!binding.value().is_string()) break;
                    const auto column = binding.value().get<std::string>();
                    if (!SafeKey(binding.key()) || !SafeKey(column) || !std::regex_match(binding.key(), ParameterPattern) ||
                        !std::regex_match(column, ParameterPattern)) break;
                    action.bindings.emplace(binding.key(), column);
                }
                if (action.bindings.size() != bindings.size()) continue;
            }
            const auto& hints = Member(operation, "fields");
            if (BoundedArray(hints, 32)) {
                for (const auto& hint : hints) {
                    const auto name = String(hint, "name");
                    Field field{String(hint, "label"), String(hint, "widget"), {}};
                    if (!SafeKey(name) || !std::regex_match(name, ParameterPattern) || !Label(field.label)) continue;
                    if (field.widget == "select") {
                        const auto& options = Member(hint, "options");
                        if (!BoundedArray(options, 24)) continue;
                        for (const auto& option : options) {
                            const auto label = String(option, "label");
                            const auto& value = Member(option, "value");
                            if (!Label(label) || (!value.is_number() && !value.is_boolean() &&
                                !(value.is_string() && SafeText(value.get_ref<const std::string&>(), 256) == value))) continue;
                            field.options.emplace_back(label, value);
                        }
                        if (field.options.empty()) continue;
                    }
                    action.fields.emplace(name, std::move(field));
                }
            }
            actionIds.insert(action.operation);
            section.actions.push_back(std::move(action));
        }
        if (section.actions.empty()) continue;
        sectionIds.insert(section.id);
        sections.push_back(std::move(section));
    }
    return sections;
}

bool IsOperatorRoute(std::string_view origin, std::string_view url) {
    if (origin.empty() || url.rfind(origin, 0) != 0 || url.find_first_of("\\#") != std::string_view::npos ||
        std::any_of(url.begin(), url.end(), [](unsigned char ch) { return ch <= 32 || ch == 127; })) return false;
    url.remove_prefix(origin.size());
    const auto path = url.substr(0, url.find('?'));
    if (path.rfind("/api/auth/v1/", 0) != 0 && path.rfind("/api/cdn/v1/", 0) != 0) return false;
    // Keep path interpretation identical across the client, gateway and API.
    // Query values are allowed to contain encoded URLs and other metadata.
    for (const auto& segment : Split(path.substr(1), '/')) {
        if (segment.empty() || segment == "." || segment == "..") return false;
        static const std::regex reservedEscape(R"(%(?:2[eEfF5]|5[cC]|0[0-9a-fA-F]|1[0-9a-fA-F]|7[fF]))");
        if (std::regex_search(segment, reservedEscape)) return false;
    }
    return true;
}

bool IsRead(const Endpoint& endpoint) { return endpoint.method == "GET" || endpoint.method == "HEAD"; }

bool UsesPublishedAuthRoute(const Endpoint& endpoint, Publisher publisher) {
    return publisher == Publisher::Auth || endpoint.path == "/api/auth/v1/cdn/read-policies";
}

std::optional<Endpoint> DecodeEndpoint(const Json& value, Publisher publisher, const std::string& expected) {
    Endpoint endpoint;
    endpoint.operation = String(value, "operation");
    endpoint.method = String(value, "method");
    endpoint.path = String(value, "path");
    const auto authentication = String(value, "authentication");
    endpoint.authenticationRequired = authentication == "required";
    if (endpoint.operation != expected || !std::regex_match(expected, OperationPattern) ||
        !Core::IsSecureHttpMethod(endpoint.method) || endpoint.path.size() > 400 ||
        (authentication != "required" && authentication != "none" && authentication != "optional") ||
        String(Member(value, "returns"), "content_type") != "application/json") return std::nullopt;
    const std::string_view root = "/api/auth/v1/";
    if (publisher == Publisher::Auth) {
        if (!AuthOperation(expected) || endpoint.path.rfind(root, 0) != 0) return std::nullopt;
        auto first = endpoint.path.substr(root.size(), endpoint.path.find('/', root.size()) - root.size());
        std::transform(first.begin(), first.end(), first.begin(), [](unsigned char c) {
            return static_cast<char>(c >= 'A' && c <= 'Z' ? c + ('a' - 'A') : c);
        });
        if (first == "internal" || first == "_internal" || first == "private" ||
            first == "_private" || first == "discovery" || first == "_discovery") return std::nullopt;
    } else if (!CdnOperation(endpoint)) {
        return std::nullopt;
    }
    std::vector<std::string> placeholders;
    for (const auto& part : Split(std::string_view(endpoint.path).substr(1), '/')) {
        std::smatch match;
        if (std::regex_match(part, match, PlaceholderPattern)) placeholders.push_back(match[1]);
        else if (!std::regex_match(part, RoutePartPattern)) return std::nullopt;
    }
    std::set<std::pair<std::string, std::string>> unique;
    std::vector<std::string> pathParameters;
    for (const auto* list : {"required", "optional"}) {
        const auto& parameters = Member(value, list);
        const bool required = std::string_view(list) == "required";
        if (!BoundedArray(parameters, 24)) return std::nullopt;
        for (const auto& item : parameters) {
            Parameter parameter{String(item, "name"), String(item, "type"), String(item, "location"),
                                SafeText(String(item, "description"), 240), required};
            if (!SafeKey(parameter.name) || !std::regex_match(parameter.name, ParameterPattern) ||
                !unique.emplace(parameter.location, parameter.name).second) return std::nullopt;
            if (parameter.location == "path") {
                if (!parameter.required || !ScalarType(parameter.type)) return std::nullopt;
                pathParameters.push_back(parameter.name);
            } else if (parameter.location == "query") {
                if (!ScalarType(parameter.type)) return std::nullopt;
            } else if (parameter.location != "body" || IsRead(endpoint) ||
                       (!ScalarType(parameter.type) && parameter.type != "array" && parameter.type != "object")) {
                return std::nullopt;
            }
            endpoint.parameters.push_back(std::move(parameter));
        }
    }
    if (pathParameters != placeholders) return std::nullopt;
    return endpoint;
}

const Json* PathValue(const Json& value, std::string_view path) {
    if (path.empty()) return &value;
    if (!DataPath(std::string(path))) return nullptr;
    auto* item = &value;
    for (const auto& part : Split(path, '.')) {
        if (!item->is_object()) return nullptr;
        const auto field = item->find(part);
        if (field == item->end()) return nullptr;
        item = &*field;
    }
    return item;
}

bool IsJsonType(const Json& value, const std::string& type) {
    if (type == "string") return value.is_string();
    if (type == "integer") return value.is_number_integer();
    if (type == "number") return value.is_number();
    if (type == "boolean") return value.is_boolean();
    if (type == "array") return value.is_array();
    return type == "object" && value.is_object();
}

bool IsJsonMediaType(const std::string& value) {
    auto base = value.substr(0, value.find(';'));
    std::transform(base.begin(), base.end(), base.begin(), [](unsigned char c) {
        return static_cast<char>(c >= 'A' && c <= 'Z' ? c + ('a' - 'A') : c);
    });
    return base == "application/json" || base == "application/problem+json";
}

std::optional<Core::SecureHttpsRequest> BuildRequest(const std::string& origin, const Endpoint& endpoint,
    Publisher publisher, const std::vector<std::optional<Json>>& values, std::string& error) {
    if (origin.empty() || values.size() != endpoint.parameters.size()) return std::nullopt;
    std::string path = endpoint.path;
    std::string query;
    auto body = Json::object();
    for (std::size_t index = 0; index < values.size(); ++index) {
        const auto& parameter = endpoint.parameters[index];
        const auto& value = values[index];
        if (!value && !parameter.required) continue;
        if (!value || !IsJsonType(*value, parameter.type)) {
            error = "Enter a valid " + parameter.type + " for " + parameter.name + ".";
            return std::nullopt;
        }
        if (parameter.location == "body") {
            body[parameter.name] = *value;
            continue;
        }
        const auto text = value->is_string() ? value->get<std::string>() : value->dump();
        if (parameter.location == "path") {
            if (text.empty() || text == "." || text == ".." || text.size() > 256 ||
                text.find_first_of("/\\%?#") != std::string::npos || SafeText(text, 256) != text) {
                error = "Enter a valid path value for " + parameter.name + ".";
                return std::nullopt;
            }
            const auto placeholder = "{" + parameter.name + "}";
            const auto offset = path.find(placeholder);
            if (offset == std::string::npos) return std::nullopt;
            path.replace(offset, placeholder.size(), Encode(text));
        } else {
            query += (query.empty() ? "?" : "&") + parameter.name + "=" + Encode(text);
        }
    }
    Core::SecureHttpsRequest request;
    request.url = origin + path + query;
    request.method = endpoint.method;
    request.timeoutMs = 6000;
    request.maxResponseBytes = ResponseLimit;
    request.headers["Accept"] = "application/json";
    if (UsesPublishedAuthRoute(endpoint, publisher)) request.headers[OperationHeader] = endpoint.operation;
    if (publisher == Publisher::Cdn && UsesPublishedAuthRoute(endpoint, publisher) && !IsRead(endpoint) &&
        body.value("confirm", Json{}) != true) {
        error = "An explicit confirmation is required to change a CDN policy.";
        return std::nullopt;
    }
    if (!body.empty()) {
        request.body = body.dump(-1, ' ', false, Json::error_handler_t::replace);
        request.headers["Content-Type"] = "application/json";
    }
    if (request.url.size() > 2048 || request.body.size() > 32 * 1024) {
        error = "The request exceeds the management input limits.";
        return std::nullopt;
    }
    return request;
}

} // namespace AegisDashboard
