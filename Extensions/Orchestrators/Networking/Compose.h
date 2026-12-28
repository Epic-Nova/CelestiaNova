#pragma once

#ifndef _WIN32
#include "Utils/LocalProcess.h"
#include "Utils/PrivateDirectory.h"
#include "json.hpp"
#include <sstream>

namespace Networking {
inline std::vector<std::string> ComposeArguments(const std::filesystem::path& directory, const std::string& project) {
    return {"compose", "--env-file", "/dev/null", "--project-name", project, "--file", (directory / "compose.json").string()};
}

inline nlohmann::json Compose(const std::filesystem::path& directory, const std::string& project,
                              const std::string& action) {
    auto arguments = ComposeArguments(directory, project);
    if (action == "up") arguments.insert(arguments.end(), {"up", "-d", "--wait", "--wait-timeout", "160", "--force-recreate"});
    else if (action == "down") arguments.push_back("down");
    else if (action == "status") arguments.insert(arguments.end(), {"ps", "-a", "--format", "json"});
    else throw std::invalid_argument("Expected up, down or status.");
    Core::LocalProcess::Options options;
    options.timeout = std::chrono::minutes(5);
    options.workingDirectory = directory.string();
    const auto result = Core::LocalProcess::Run("docker", arguments, options);
    if (result.exitCode || !result.error.empty())
        throw std::runtime_error("Docker Compose failed. Check the local engine, images, mounts and port assignments.");
    nlohmann::json receipt{{"project", project}, {"status", action == "up" ? "started" : action == "down" ? "stopped" : "observed"}};
    if (action == "status") {
        auto services = nlohmann::json::array();
        std::istringstream lines(result.output);
        for (std::string line; std::getline(lines, line);) {
            const auto item = nlohmann::json::parse(line, nullptr, false);
            if (item.is_object() && item.contains("Service"))
                services.push_back({{"service", item.at("Service")}, {"state", item.at("State")}, {"health", item.value("Health", "")}});
        }
        receipt["services"] = std::move(services);
    }
    return receipt;
}
} // namespace Networking
#endif
