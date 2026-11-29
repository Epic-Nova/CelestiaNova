#pragma once

#include <functional>
#include <memory>
#include <optional>
#include <string>

namespace AuthenticationProviders {

using RegistryCompletion = std::function<void(std::optional<std::string>)>;
using RegistryFetch = std::function<void(RegistryCompletion)>;

class Placement {
public:
    virtual ~Placement() = default;
    virtual bool IsListening() const = 0;
};

// With no placement configuration the extension continues to report Auth health.
std::unique_ptr<Placement> StartPlacement(RegistryFetch fetch);

} // namespace AuthenticationProviders
