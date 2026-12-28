#pragma once

#include <cstdint>
#include <string>
#include <vector>

namespace WireGuard {

struct Tunnel {
    std::string address;
    std::string peer;
    std::uint32_t port;
    std::string directory;
};

// Optional interface keeps the v1 tunnel value and provider ABI unchanged.
class IAdditionalPeers {
public:
    virtual ~IAdditionalPeers() = default;
    virtual std::vector<std::string> AdditionalPeerAddresses() const = 0;
};

class ITunnelProvider {
public:
    virtual ~ITunnelProvider() = default;
    // Preparation is idempotent and refuses a conflicting saved peer.
    virtual Tunnel TunnelFor(const std::string& profile, bool prepare) = 0;
};

} // namespace WireGuard
