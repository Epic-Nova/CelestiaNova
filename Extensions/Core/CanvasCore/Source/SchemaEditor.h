#pragma once

#include <functional>
#include <optional>
#include <string>

namespace CanvasCore {
// The owner supplies a JSON Schema, a collection and semantic validation.
// Canvas only returns a confirmed draft. It never writes application state.
struct CollectionRequest {
    std::string title, schema, field, document;
    std::function<std::string(const std::string&)> validate;
};

class ISchemaEditor {
public:
    virtual ~ISchemaEditor() = default;
    virtual std::optional<std::string> EditCollection(const CollectionRequest& request) = 0;
};
} // namespace CanvasCore
