#pragma once

#include "ExtensionSpecific/ISecureHttpTransport.h"

#include <optional>
#include <string>
#include <string_view>

namespace AegisLogin {

// Ingress and the gateway limit the complete Authorization value to 7,800 bytes.
inline constexpr auto OperatorTokenLimit = 7800 - std::string_view("Bearer ").size();

inline constexpr std::string_view DeviceApprovalPath = "/network/device/";
inline constexpr std::string_view LocalApprovalOrigin = "http://127.0.0.1:4321";

// A local browser listener must never become the approval page for another network.
inline std::string ApprovalOrigin(std::string_view network, std::string_view gateway, std::string_view configured) {
    if (network == "local-dev") return std::string(LocalApprovalOrigin);
    if (network == "epic-nova" && !configured.empty() && configured != LocalApprovalOrigin)
        return std::string(configured);
    return std::string(gateway);
}

struct Pkce {
    std::string verifier;
    std::string challenge;
};

struct DeviceAuthorization {
    std::string deviceCode;
    std::string userCode;
    std::string verificationUri;
    unsigned expiresInSeconds = 0;
    unsigned intervalSeconds = 0;
};

enum class DeviceTokenStatus { Granted, Pending, SlowDown, Denied, Expired, TransportError, Invalid };

struct DeviceTokenResult {
    DeviceTokenStatus status = DeviceTokenStatus::Invalid;
    std::string accessToken;
    unsigned expiresInSeconds = 0;
};

bool IsTrustedOrigin(std::string_view origin, bool allowLoopbackTest);
std::optional<Core::SecureHttpsRequest> BuildDeviceAuthorizationRequest(
    std::string_view gatewayOrigin, const Pkce& pkce, bool allowLoopbackTest);
std::optional<Core::SecureHttpsRequest> BuildDeviceTokenRequest(
    std::string_view gatewayOrigin, std::string_view deviceCode, const Pkce& pkce, bool allowLoopbackTest);
std::optional<DeviceAuthorization> ParseDeviceAuthorization(
    const Core::SecureHttpsResponse& response, std::string_view portalOrigin, bool allowLoopbackTest);
DeviceTokenResult ParseDeviceToken(const Core::SecureHttpsResponse& response);

} // namespace AegisLogin
