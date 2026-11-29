#pragma once

#include <optional>
#include <string>

namespace Core {

struct PkceChallenge {
    // Keep the verifier in memory for the pending authorization exchange only.
    std::string verifier;
    std::string challenge;
};

class IPkceChallengeProvider {
public:
    virtual ~IPkceChallengeProvider() = default;
    virtual std::optional<PkceChallenge> GeneratePkceChallenge() const = 0;
};

} // namespace Core
