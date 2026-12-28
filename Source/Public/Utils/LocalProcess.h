#pragma once

#include "Core/ModuleAPI.h"

#include <atomic>
#include <chrono>
#include <functional>
#include <string>
#include <string_view>
#include <vector>

namespace Core::LocalProcess {

struct Options {
    std::string workingDirectory;
    std::chrono::milliseconds timeout = std::chrono::seconds(25);
    std::size_t outputLimit = 256 * 1024;
    const std::atomic<bool>* cancellation = nullptr;
    std::function<void(std::string_view)> onOutput;
};

struct Result {
    int exitCode = -1;
    std::string output;
    std::string error;
};

// Start an executable with an argument vector and capture bounded child output.
NOVA_CORE_API Result Run(const std::string& executable,
                         const std::vector<std::string>& arguments,
                         const Options& options = {});

#ifdef __linux__
// Feed bounded input from an anonymous file descriptor, never through argv.
NOVA_CORE_API Result RunWithInput(const std::string& executable,
                                  const std::vector<std::string>& arguments,
                                  std::string_view input, const Options& options = {});
#endif

// For a local terminal command that intentionally uses the operating system shell.
NOVA_CORE_API Result RunShell(const std::string& command, const Options& options = {});

} // namespace Core::LocalProcess
