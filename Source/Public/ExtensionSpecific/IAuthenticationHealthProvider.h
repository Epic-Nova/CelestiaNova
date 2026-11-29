#pragma once

#include <string>

namespace Core {

class IAuthenticationHealthProvider {
public:
    virtual ~IAuthenticationHealthProvider() = default;
    virtual std::string BuildAuthenticationHealthJson() const = 0;
};

} // namespace Core
