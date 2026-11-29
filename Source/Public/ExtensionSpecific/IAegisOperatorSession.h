#pragma once

#include <cstdint>
#include <string>
#include "ExtensionSpecific/ISecureHttpTransport.h"

namespace Core {

// The caller must still let the upstream verify the Account and enforce policy
// on every operation. Session generation is only for dropping stale UI data.
class IAegisOperatorSession {
public:
    virtual ~IAegisOperatorSession() = default;
    virtual std::uint64_t OperatorSessionGeneration() const = 0;
    virtual bool AuthorizeOperatorRequest(const std::string& origin, SecureHttpsRequest& request,
                                          std::uint64_t& generation) const = 0;
};

} // namespace Core
