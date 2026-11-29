#pragma once

#include <ftxui/component/component_base.hpp>
#include <string>

namespace Core {

// Optional native body owned by the extension that declared the Canvas menu.
class ICanvasMenuBodyProvider {
public:
    virtual ~ICanvasMenuBodyProvider() = default;
    virtual ftxui::Component BuildCanvasMenuBody(const std::string& menuId) = 0;
};

} // namespace Core
