#pragma once

#include "ExtensionSpecific/ISecureHttpTransport.h"

#include <optional>
#include <string>
#include <string_view>

namespace AegisLogin {

inline constexpr std::string_view DeviceApprovalPath = "/network/device/";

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
