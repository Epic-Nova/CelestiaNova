#pragma once

#include <cstddef>
#include <string>
#include <utility>
#include <vector>

namespace Core {

struct LocalIngressRequest {
    std::string peerAddress;
    std::string method;
    std::string target;
    std::string version;
    std::vector<std::pair<std::string, std::string>> headers;
    std::size_t bodyBytes = 0;
};

struct LocalIngressDecision {
    bool allowed = false;
    int statusCode = 403;
    std::string reason = "ingress_denied";
};

// Header-only extension-owned contract. No NovaCore DLL ABI additions.
class ILocalIngressPolicy {
public:
    virtual ~ILocalIngressPolicy() = default;
    virtual bool IsLocalIngressPolicyActive() const = 0;
    virtual LocalIngressDecision EvaluateLocalIngress(const LocalIngressRequest& request) const = 0;
};

} // namespace Core
