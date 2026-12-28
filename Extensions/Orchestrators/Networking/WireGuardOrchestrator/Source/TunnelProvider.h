#pragma once

#include <cstdint>
#include <string>

namespace WireGuard {

struct Tunnel {
    std::string address;
    std::string peer;
    std::uint32_t port;
    std::string directory;
};

class ITunnelProvider {
public:
    virtual ~ITunnelProvider() = default;
    // Preparation is idempotent and refuses a conflicting saved peer.
    virtual Tunnel TunnelFor(const std::string& profile, bool prepare) = 0;
};

} // namespace WireGuard
