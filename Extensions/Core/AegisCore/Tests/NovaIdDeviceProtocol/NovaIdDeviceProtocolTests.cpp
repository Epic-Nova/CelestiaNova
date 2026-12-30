#include "NovaIdDeviceProtocol.h"

#include <json.hpp>

#include <cstdlib>
#include <iostream>
#include <string>
#include <string_view>
#include <utility>

namespace {

using namespace AegisLogin;
using Json = nlohmann::json;

const Pkce TestProof{
    "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk",
    "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
};
constexpr std::string_view Gateway = "https://gateway.example:8443";
constexpr std::string_view Portal = "https://portal.example";
constexpr std::string_view DeviceCode = "abcdefghijklmnopqrstuvwxyz0123456789ABCDEFG";
constexpr std::string_view UserCode = "ABCDE-23456";
constexpr auto OperationHeader = "X-Epic-Nova-Auth-Operation";
constexpr auto AuthorizationOperation = "native-login.device-authorization";
constexpr auto TokenOperation = "native-login.device-token";

void Expect(bool passed, const char* context) {
    if (!passed) {
        std::cerr << context << '\n';
        std::exit(EXIT_FAILURE);
    }
}

Core::SecureHttpsResponse JsonReply(unsigned long status, const char* operation, const Json& body) {
    return {true, status, body.dump(), {}, "Application/JSON; charset=utf-8", operation};
}

Json AuthorizationBody() {
    return {{"device_code", DeviceCode}, {"user_code", UserCode},
        {"verification_uri", std::string(Portal) + std::string(DeviceApprovalPath)},
        {"expires_in", 600}, {"interval", 5}};
}

Json TokenBody() {
    return {{"access_token", "example.operator.signature"}, {"token_type", "Bearer"}, {"expires_in", 300}};
}

void TestOrigins() {
    Expect(ApprovalOrigin("local-dev", "https://localhost:8443", "") == LocalApprovalOrigin, "Dev-only browser default");
    Expect(ApprovalOrigin("local-dev", Gateway, Portal) == LocalApprovalOrigin, "Dev cannot reuse the Epic Nova portal");
    Expect(ApprovalOrigin("epic-nova", Gateway, LocalApprovalOrigin) == Gateway, "Dev override cannot affect Epic Nova");
    Expect(ApprovalOrigin("epic-nova", Gateway, Portal) == Portal, "Epic Nova portal override");
    Expect(ApprovalOrigin("partner", Gateway, Portal) == Gateway, "Partner must use its own gateway");
    Expect(IsTrustedOrigin(Gateway, false), "HTTPS origin with port");
    Expect(IsTrustedOrigin("https://nested.portal.example", false), "HTTPS nested origin");
    Expect(IsTrustedOrigin("http://127.0.0.1:3020", true), "Explicit IPv4 loopback");
    Expect(IsTrustedOrigin("http://localhost", true), "Explicit localhost");
    Expect(!IsTrustedOrigin("http://localhost", false), "Loopback requires test mode");
    for (const auto* origin : {"http://gateway.example", "http://127.0.0.2", "http://127.1",
        "https://", "https://-portal.example", "https://portal..example", "https://portal.example.",
        "https://portal.example/", "https://portal.example?query", "https://portal.example#fragment",
        "https://portal.example\\x", "https://portal.example\n", "https://portal.example:65536",
        "https://portal.example:0", "https://portal.example:00080", "https://portal.example:443@evil.example",
        "https://user:password@portal.example", "https://portal.example%2Fother", "https://portal.example:443:443"}) {
        Expect(!IsTrustedOrigin(origin, true), "Rejected ambiguous origin");
    }
}

void TestRequests() {
    const auto request = BuildDeviceAuthorizationRequest(Gateway, TestProof, false);
    Expect(request.has_value(), "Device authorization request");
    Expect(request->url == std::string(Gateway) + "/api/auth/v1/native-login/device-authorization" &&
        request->method == "POST" && request->headers.at("Content-Type") == "application/json" &&
        request->headers.at(OperationHeader) == AuthorizationOperation && request->maxResponseBytes <= 16384 &&
        request->timeoutMs == Core::SecureHttpsRequest{}.timeoutMs,
        "Bound authorization request metadata");
    Expect(Json::parse(request->body) == Json{{"client_id", "celestia-native"},
        {"code_challenge", TestProof.challenge}, {"code_challenge_method", "S256"}},
        "Authorization request carries only the public challenge");

    const auto poll = BuildDeviceTokenRequest(Gateway, DeviceCode, TestProof, false);
    Expect(poll.has_value(), "Token request");
    Expect(poll->url == std::string(Gateway) + "/api/auth/v1/native-login/device-token" &&
        poll->method == "POST" && poll->headers.at(OperationHeader) == TokenOperation && poll->timeoutMs == 26000,
        "Bound token request with time to receive the held reply");
    Expect(Json::parse(poll->body) == Json{{"client_id", "celestia-native"},
        {"device_code", DeviceCode}, {"code_verifier", TestProof.verifier}, {"wait_seconds", 20}},
        "Only the token request asks the gateway to wait for approval");
    Expect(!BuildDeviceAuthorizationRequest(Gateway, {TestProof.verifier, "bad"}, false), "Rejected malformed challenge");
    Expect(!BuildDeviceTokenRequest(Gateway, DeviceCode, {"short", TestProof.challenge}, false), "Rejected malformed verifier");
    Expect(!BuildDeviceTokenRequest(Gateway, "invalid device code", TestProof, false), "Rejected malformed device code");
    Expect(!BuildDeviceTokenRequest("http://localhost", DeviceCode, TestProof, false), "Token exchange requires TLS normally");
}

void TestAuthorization() {
    auto body = AuthorizationBody();
    const auto result = ParseDeviceAuthorization(JsonReply(200, AuthorizationOperation, body), Portal, false);
    Expect(result && result->deviceCode == DeviceCode && result->userCode == UserCode &&
        result->verificationUri == std::string(Portal) + std::string(DeviceApprovalPath) &&
        result->expiresInSeconds == 600 && result->intervalSeconds == 5, "Valid native authorization reply");
    for (const auto* unsafeUrl : {"https://evil.example/network/device/", "https://portal.example.evil.test/network/device/",
        "https://portal.example@evil.test/network/device/", "https://portal.example/network/device/?user_code=ABCDE-23456",
        "https://portal.example/network/device/#first", "https://portal.example/redirect", "https://portal.example/network/device"}) {
        body["verification_uri"] = unsafeUrl;
        Expect(!ParseDeviceAuthorization(JsonReply(200, AuthorizationOperation, body), Portal, false),
            "Approval launcher only receives the exact trusted Portal path");
    }
    body["verification_uri"] = "http://127.0.0.1:3020/network/device/";
    Expect(ParseDeviceAuthorization(JsonReply(200, AuthorizationOperation, body), "http://127.0.0.1:3020", true).has_value(),
        "Explicit loopback development approval");
    Expect(!ParseDeviceAuthorization(JsonReply(200, AuthorizationOperation, body), "http://127.0.0.1:3020", false),
        "Loopback approval disabled outside local test mode");
    body = AuthorizationBody();
    const auto checkMember = [&](const char* key, Json invalid) {
        auto altered = body;
        altered[key] = std::move(invalid);
        Expect(!ParseDeviceAuthorization(JsonReply(200, AuthorizationOperation, altered), Portal, false),
            "Invalid device authorization field");
    };
    checkMember("interval", 0);
    checkMember("interval", 4);
    checkMember("interval", 601);
    checkMember("expires_in", 601);
    checkMember("expires_in", -1);
    checkMember("expires_in", "600");
    checkMember("expires_in", 600.0);
    checkMember("user_code", "ABCD\r-23456");
    checkMember("user_code", "ABCIO-23456");
    checkMember("device_code", "short");
    auto wrongRoute = JsonReply(200, TokenOperation, body);
    Expect(!ParseDeviceAuthorization(wrongRoute, Portal, false), "Rejected unrelated operation header");
    auto deep = JsonReply(200, AuthorizationOperation, body);
    deep.body = deep.body.substr(0, deep.body.size() - 1) + ",\"unknown\":[[[[[[true]]]]]]}";
    Expect(!ParseDeviceAuthorization(deep, Portal, false), "Rejected deep JSON");
}

void TestToken() {
    const auto testToken = TokenBody();
    const auto granted = ParseDeviceToken(JsonReply(200, TokenOperation, testToken));
    Expect(granted.status == DeviceTokenStatus::Granted && granted.expiresInSeconds == 300 &&
        granted.accessToken == "example.operator.signature", "Valid native operator token reply");
    for (const auto& [code, status] : {std::pair{"authorization_pending", DeviceTokenStatus::Pending},
        {"slow_down", DeviceTokenStatus::SlowDown}, {"access_denied", DeviceTokenStatus::Denied},
        {"expired_token", DeviceTokenStatus::Expired}, {"invalid_grant", DeviceTokenStatus::Invalid}}) {
        const auto result = ParseDeviceToken(JsonReply(400, TokenOperation, {{"error", code}}));
        Expect(result.status == status && result.accessToken.empty() && result.expiresInSeconds == 0, "OAuth error mapping");
    }
    const auto invalid = [](const Core::SecureHttpsResponse& reply) {
        Expect(ParseDeviceToken(reply).status == DeviceTokenStatus::Invalid, "Malformed response never grants an operator token");
    };
    auto modified = testToken;
    const auto atLimit = "a.b." + std::string(7793 - 4, 'x');
    modified["access_token"] = atLimit;
    Expect(ParseDeviceToken(JsonReply(200, TokenOperation, modified)).status == DeviceTokenStatus::Granted,
           "Device token fits the 7800-byte Authorization value");
    modified["access_token"] = atLimit + "x";
    invalid(JsonReply(200, TokenOperation, modified));
    modified["access_token"] = "example.operator.sample\r\n";
    invalid(JsonReply(200, TokenOperation, modified));
    modified["access_token"] = "example.too.many.fragments";
    invalid(JsonReply(200, TokenOperation, modified));
    modified = testToken;
    modified["refresh_token"] = "unexpected";
    invalid(JsonReply(200, TokenOperation, modified));
    modified = testToken;
    modified["expires_in"] = 301;
    invalid(JsonReply(200, TokenOperation, modified));
    modified["expires_in"] = 9223372036854775808ULL;
    invalid(JsonReply(200, TokenOperation, modified));
    modified = testToken;
    modified["token_type"] = "Basic";
    invalid(JsonReply(200, TokenOperation, modified));
    invalid(JsonReply(401, TokenOperation, testToken));
    invalid(JsonReply(200, AuthorizationOperation, testToken));
    auto reply = JsonReply(200, TokenOperation, testToken);
    reply.contentType = "application/jsonp";
    invalid(reply);
    reply.contentType = "application/json";
    reply.body = std::string(16 * 1024 + 1, 'x');
    invalid(reply);
    reply.body = "{\"access_token\":\"bad\",\"access_token\":\"example.operator.signature\",\"token_type\":\"Bearer\",\"expires_in\":300}";
    invalid(reply);
    Expect(ParseDeviceToken({}).status == DeviceTokenStatus::TransportError, "Transport failure is retryable");
    Expect(ParseDeviceToken(JsonReply(429, "", {})).status == DeviceTokenStatus::SlowDown, "Rate limit delays polling");
    Expect(ParseDeviceToken(JsonReply(503, TokenOperation, {})).status == DeviceTokenStatus::TransportError,
        "Upstream unavailability is retryable");
}

} // namespace

int main() {
    TestOrigins();
    TestRequests();
    TestAuthorization();
    TestToken();
}
