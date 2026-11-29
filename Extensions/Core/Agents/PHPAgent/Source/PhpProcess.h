#pragma once

#include <string>
#include <vector>

namespace Core::PhpProcess {

struct Result {
    int exitCode = -1;
    std::string output;
};

Result Run(const std::vector<std::string>& arguments);

} // namespace Core::PhpProcess
