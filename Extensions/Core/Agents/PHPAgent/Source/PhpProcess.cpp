#include "PhpProcess.h"
#include "Utils/LocalProcess.h"

#include <utility>

namespace Core::PhpProcess {

Result Run(const std::vector<std::string>& arguments) {
    auto result = LocalProcess::Run("php", arguments);
    if (!result.error.empty()) {
        return {-1, "PHP could not start or exceeded its time or output limit."};
    }
    return {result.exitCode, std::move(result.output)};
}

} // namespace Core::PhpProcess
