#pragma once

#include "Core/ModuleAPI.h"

#include <filesystem>
#include <string>

namespace Utils {

// Reads only packaged descriptor metadata. It never loads an extension or reads runtime values.
NOVA_CORE_API std::string DescribeExtensionParameters(
    const std::filesystem::path& extensionsDirectory,
    const std::string& extensionId);

} // namespace Utils
