#pragma once

#include <string>

namespace Core {

// Providers submit schema data and handle validated actions. The terminal,
// event loop and all drawing stay on the Canvas side of the module boundary.
// Use a distinct RTTI identity so a stale plugin cannot satisfy a dynamic_cast
// with the incompatible return-by-component vtable.
class ICanvasMenuBodyProviderV2 {
public:
    virtual ~ICanvasMenuBodyProviderV2() = default;
    // False means the provider does not own this menu. A network client can
    // distinguish an explicit quit from returning to the local workspace.
    virtual bool RunCanvasMenuBody(const std::string& menuId, bool mouse, bool* quit = nullptr) = 0;
};

using ICanvasMenuBodyProvider = ICanvasMenuBodyProviderV2;

} // namespace Core
