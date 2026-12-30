#include "NovaIdDeviceProtocol.h"

#include <json.hpp>

#include <algorithm>
#include <charconv>
#include <set>
#include <stdexcept>
#include <system_error>

namespace AegisLogin {
namespace {

using Json = nlohmann::json;

constexpr std::string_view ClientId = "celestia-native";
constexpr std::string_view AuthorizationPath = "/api/auth/v1/native-login/device-authorization";
constexpr std::string_view TokenPath = "/api/auth/v1/native-login/device-token";
constexpr auto OperationHeader = "X-Epic-Nova-Auth-Operation";
constexpr auto AuthorizationOperation = "native-login.device-authorization";
constexpr auto TokenOperation = "native-login.device-token";
constexpr std::size_t ResponseLimit = 16 * 1024;
constexpr unsigned TokenWaitSeconds = 20;
constexpr unsigned TokenTimeoutMs = 26000;

bool IsAlphanumeric(char ch) {
    return (ch >= 'A' && ch <= 'Z') || (ch >= 'a' && ch <= 'z') || (ch >= '0' && ch <= '9');
}

bool IsDnsHost(std::string_view host) {
    if (host.empty() || host.size() > 253 || host.back() == '.') return false;
    while (!host.empty()) {
        const auto dot = host.find('.');
        const auto label = host.substr(0, dot);
        if (label.empty() || label.size() > 63 || !IsAlphanumeric(label.front()) ||
            !IsAlphanumeric(label.back()) ||
            !std::all_of(label.begin(), label.end(), [](char ch) { return IsAlphanumeric(ch) || ch == '-'; })) {
            return false;
        }
        if (dot == std::string_view::npos) return true;
        host.remove_prefix(dot + 1);
    }
    return false;
}

bool IsPort(std::string_view port) {
    if (port.empty() || port.size() > 5 || port.front() == '0') return false;
    unsigned number = 0;
    const auto result = std::from_chars(port.data(), port.data() + port.size(), number);
    return result.ec == std::errc{} && result.ptr == port.data() + port.size() && number <= 65535;
}

bool IsBase64Url(std::string_view value) {
    return std::all_of(value.begin(), value.end(), [](char ch) { return IsAlphanumeric(ch) || ch == '-' || ch == '_'; });
}

bool IsPkceVerifier(std::string_view value) {
    return value.size() >= 43 && value.size() <= 128 &&
        std::all_of(value.begin(), value.end(), [](char ch) {
            return IsAlphanumeric(ch) || ch == '-' || ch == '_' || ch == '.' || ch == '~';
        });
}

bool IsDeviceCode(std::string_view value) {
    return value.size() == 43 && IsBase64Url(value);
}

bool IsUserCode(std::string_view value) {
    constexpr std::string_view alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789";
    return value.size() == 11 && value[5] == '-' &&
        value.substr(0, 5).find_first_not_of(alphabet) == std::string_view::npos &&
        value.substr(6).find_first_not_of(alphabet) == std::string_view::npos;
}

bool IsCompactBearer(std::string_view value) {
    if (value.empty() || value.size() > OperatorTokenLimit) return false;
    const auto first = value.find('.');
    const auto second = first == std::string_view::npos ? first : value.find('.', first + 1);
    return first != std::string_view::npos && second != std::string_view::npos &&
        first > 0 && second > first + 1 && second + 1 < value.size() &&
        IsBase64Url(value.substr(0, first)) && IsBase64Url(value.substr(first + 1, second - first - 1)) &&
        IsBase64Url(value.substr(second + 1));
}

Core::SecureHttpsRequest BuildRequest(std::string_view origin, std::string_view path,
                                    const char* operation, const Json& input) {
    Core::SecureHttpsRequest request;
    request.url = std::string(origin) + std::string(path);
    request.method = "POST";
    request.body = input.dump();
    request.headers = {{"Accept", "application/json"}, {"Content-Type", "application/json"},
                       {OperationHeader, operation}};
    request.maxResponseBytes = ResponseLimit;
    return request;
}

bool IsJsonMediaType(std::string_view type) {
    if (type.size() > 120) return false;
    type = type.substr(0, type.find(';'));
    const auto start = type.find_first_not_of(" \t");
    if (start == std::string_view::npos) return false;
    type = type.substr(start, type.find_last_not_of(" \t") - start + 1);
    constexpr std::string_view jsonType = "application/json";
    return type.size() == jsonType.size() && std::equal(type.begin(), type.end(), jsonType.begin(), [](char a, char b) {
        return (a >= 'A' && a <= 'Z' ? static_cast<char>(a - 'A' + 'a') : a) == b;
    });
}

std::optional<Json> ParseObject(const Core::SecureHttpsResponse& response, const char* operation) {
    if (response.publishedOperation != operation || response.body.empty() ||
        response.body.size() > ResponseLimit || !IsJsonMediaType(response.contentType)) return std::nullopt;
    std::set<std::string> keys;
    bool invalid = false;
    try {
        auto document = Json::parse(response.body, [&](int depth, Json::parse_event_t event, Json& value) {
            if (depth > 4) throw std::runtime_error("Device response exceeds JSON depth limit");
            if (depth == 1 && event == Json::parse_event_t::key &&
                !keys.insert(value.get<std::string>()).second) invalid = true;
            return true;
        }, false);
        if (!invalid && document.is_object()) return document;
    } catch (const std::exception&) {
        return std::nullopt;
    }
    return std::nullopt;
}

std::string_view StringMember(const Json& document, const char* key) {
    const auto member = document.find(key);
    return member != document.end() && member->is_string() ? member->get_ref<const std::string&>() : std::string_view{};
}

unsigned SecondsMember(const Json& document, const char* key, unsigned maxSeconds) {
    const auto member = document.find(key);
    if (member == document.end() || !member->is_number_unsigned()) return 0;
    const auto seconds = member->get<Json::number_unsigned_t>();
    return seconds > maxSeconds ? 0 : static_cast<unsigned>(seconds);
}

} // namespace

bool IsTrustedOrigin(std::string_view origin, bool allowLoopbackTest) {
    if (origin.size() > 270) return false;
    const bool https = origin.rfind("https://", 0) == 0;
    if (https) origin.remove_prefix(8);
    else if (allowLoopbackTest && origin.rfind("http://", 0) == 0) origin.remove_prefix(7);
    else return false;

    const auto colon = origin.find(':');
    const auto host = origin.substr(0, colon);
    if (colon != std::string_view::npos && !IsPort(origin.substr(colon + 1))) return false;
    return https ? IsDnsHost(host) : host == "127.0.0.1" || host == "localhost";
}

std::optional<Core::SecureHttpsRequest> BuildDeviceAuthorizationRequest(
    std::string_view gatewayOrigin, const Pkce& pkce, bool allowLoopbackTest) {
    if (!IsTrustedOrigin(gatewayOrigin, allowLoopbackTest) || !IsPkceVerifier(pkce.verifier) ||
        pkce.challenge.size() != 43 || !IsBase64Url(pkce.challenge)) return std::nullopt;
    return BuildRequest(gatewayOrigin, AuthorizationPath, AuthorizationOperation,
        {{"client_id", ClientId}, {"code_challenge", pkce.challenge}, {"code_challenge_method", "S256"}});
}

std::optional<Core::SecureHttpsRequest> BuildDeviceTokenRequest(
    std::string_view gatewayOrigin, std::string_view deviceCode, const Pkce& pkce, bool allowLoopbackTest) {
    if (!IsTrustedOrigin(gatewayOrigin, allowLoopbackTest) || !IsDeviceCode(deviceCode) ||
        !IsPkceVerifier(pkce.verifier)) return std::nullopt;
    auto request = BuildRequest(gatewayOrigin, TokenPath, TokenOperation,
        {{"client_id", ClientId}, {"device_code", deviceCode}, {"code_verifier", pkce.verifier},
         {"wait_seconds", TokenWaitSeconds}});
    request.timeoutMs = TokenTimeoutMs;
    return request;
}

std::optional<DeviceAuthorization> ParseDeviceAuthorization(
    const Core::SecureHttpsResponse& response, std::string_view portalOrigin, bool allowLoopbackTest) {
    if (!response.transportSucceeded || response.statusCode != 200 || !IsTrustedOrigin(portalOrigin, allowLoopbackTest)) {
        return std::nullopt;
    }
    const auto document = ParseObject(response, AuthorizationOperation);
    if (!document || document->contains("error")) return std::nullopt;

    const auto deviceCode = StringMember(*document, "device_code");
    const auto userCode = StringMember(*document, "user_code");
    const auto verificationUri = StringMember(*document, "verification_uri");
    const auto expires = SecondsMember(*document, "expires_in", 600);
    const auto interval = SecondsMember(*document, "interval", 60);
    if (!IsDeviceCode(deviceCode) || !IsUserCode(userCode) ||
        verificationUri != std::string(portalOrigin) + std::string(DeviceApprovalPath) ||
        interval < 5 || interval > expires) return std::nullopt;

    return DeviceAuthorization{std::string(deviceCode), std::string(userCode), std::string(verificationUri), expires, interval};
}

DeviceTokenResult ParseDeviceToken(const Core::SecureHttpsResponse& response) {
    if (!response.transportSucceeded || response.statusCode >= 500) return {DeviceTokenStatus::TransportError, {}, 0};
    if (response.statusCode == 429) return {DeviceTokenStatus::SlowDown, {}, 0};
    if (response.statusCode != 200 && response.statusCode != 400) return {};
    const auto document = ParseObject(response, TokenOperation);
    if (!document) return {};

    if (response.statusCode == 200) {
        const auto token = StringMember(*document, "access_token");
        const auto expires = SecondsMember(*document, "expires_in", 300);
        if (document->contains("error") || document->contains("refresh_token") || !IsCompactBearer(token) ||
            (StringMember(*document, "token_type") != "Bearer") || expires == 0) return {};
        return {DeviceTokenStatus::Granted, std::string(token), expires};
    }
    if (document->contains("access_token") || document->contains("refresh_token")) return {};
    const auto error = StringMember(*document, "error");
    if (error == "authorization_pending") return {DeviceTokenStatus::Pending, {}, 0};
    if (error == "slow_down") return {DeviceTokenStatus::SlowDown, {}, 0};
    if (error == "access_denied") return {DeviceTokenStatus::Denied, {}, 0};
    if (error == "expired_token") return {DeviceTokenStatus::Expired, {}, 0};
    return {};
}

} // namespace AegisLogin
