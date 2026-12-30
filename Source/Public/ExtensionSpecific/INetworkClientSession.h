#pragma once

#include <string>

namespace Core {

// UI session for a single explicitly selected network. The server still checks
// the signed credential and resource permissions on each protected operation.
class INetworkClientSession {
public:
    virtual ~INetworkClientSession() = default;
    virtual bool SelectNetwork(const std::string& id, const std::string& gateway, bool remember) = 0;
    virtual bool SetRememberLogin(bool enabled) = 0;
    virtual bool RememberLoginEnabled() const = 0;
    virtual bool IsNetworkAdmin() const = 0;
    virtual std::string NetworkId() const = 0;
    virtual std::string NetworkStatus() const = 0;
    virtual std::string GatewayOrigin() const = 0;
    virtual void DisconnectNetwork() = 0;
};

} // namespace Core
