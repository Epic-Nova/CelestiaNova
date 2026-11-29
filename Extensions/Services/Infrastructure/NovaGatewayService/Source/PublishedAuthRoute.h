#pragma once

#include "ExtensionSpecific/PublicApiCatalog.h"

#include <optional>
#include <string>
#include <string_view>
#include <vector>

namespace Gateway::PublishedAuth {

inline constexpr std::string_view ExternalPrefix = "/api/auth/v1/";
inline constexpr std::string_view InternalPrefix = "/api/v1/";
inline constexpr auto OperationHeader = "X-Epic-Nova-Auth-Operation";

struct Target {
    std::string path;
    std::string backend;
};

struct Match {
    const Core::PublicApiCatalog::Json* endpoint = nullptr;
    std::vector<std::string> methods;
};

bool IsPublishedTemplate(std::string_view path);
std::optional<Target> ParseTarget(std::string_view raw, std::string_view decodedPath);
Match Resolve(const Core::PublicApiCatalog::Json& endpoints, std::string_view method, std::string_view path);

} // namespace Gateway::PublishedAuth
