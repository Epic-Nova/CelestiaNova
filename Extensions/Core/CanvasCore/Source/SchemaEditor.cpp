#include "CanvasCore.h"
#include "Utils/CanvasTerminal.h"

#include <stdexcept>

std::optional<std::string> CanvasCoreModule::EditCollection(const CanvasCore::CollectionRequest& request) {
    using Json = nlohmann::json;
    if (!request.validate) throw std::invalid_argument("A collection must have a validator.");

    // Keep semantic validation with the service. Only a reviewed draft that
    // passed that exact validation can ever leave this adapter.
    std::optional<std::string> validated;
    const auto result = Core::RunCanvas({
        {"kind", "collection"}, {"title", request.title}, {"field", request.field},
        {"schema", Json::parse(request.schema)}, {"draft", Json::parse(request.document)}
    }, [&](const Json& event) -> Json {
        validated.reset();
        if (event.value("id", "") != "validate" || !event.contains("draft")) return nullptr;
        auto candidate = event.at("draft").dump();
        const auto error = request.validate(candidate);
        if (error.empty()) validated = std::move(candidate);
        return {{"valid", error.empty()}, {"notice", error}};
    });
    if (result.value("id", "") == "publish") return validated;
    return std::nullopt;
}
