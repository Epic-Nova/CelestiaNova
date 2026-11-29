#pragma once

#include <optional>
#include <string>

namespace Core {

class IOperatorCredentialVault {
public:
    virtual ~IOperatorCredentialVault() = default;
    virtual bool SaveOperatorSession(const std::string& session) = 0;
    virtual std::optional<std::string> ReadOperatorSession() const = 0;
    virtual void ClearOperatorSession() = 0;
};

} // namespace Core
