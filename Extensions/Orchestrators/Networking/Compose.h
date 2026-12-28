#pragma once

#ifndef _WIN32
#include "Utils/LocalProcess.h"
#include "Utils/PrivateDirectory.h"
#include "json.hpp"
#include <sstream>

namespace Networking {
// Ignore the shell search path when launching privileged deployment tools.
inline std::string Tool(const std::string& name) {
    if (name != "docker" && name != "dig") throw std::invalid_argument("Unknown deployment executable.");
    const auto* override = std::getenv(name == "docker" ? "CELESTIA_DOCKER_BINARY" : "CELESTIA_DIG_BINARY");
    struct stat system{};
    if (stat("/usr/bin", &system) || (system.st_mode & 0022)) throw std::runtime_error("Unsafe system tool directory.");
    for (const auto& candidate : {override ? std::string(override) : std::string(), "/usr/bin/" + name, "/usr/local/bin/" + name}) {
        if (candidate.empty()) continue;
        struct stat info{};
        if (std::filesystem::path(candidate).is_absolute() && !stat(candidate.c_str(), &info) &&
            S_ISREG(info.st_mode) && (info.st_uid == 0 || info.st_uid == geteuid() || info.st_uid == system.st_uid) &&
            !(info.st_mode & 0022) && access(candidate.c_str(), X_OK) == 0) return candidate;
        if (override && *override) break;
    }
    throw std::runtime_error("Missing or unsafe absolute executable for " + name + ".");
}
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
    if ((action == "up" || action == "down") && project.rfind("celestia-dns-", 0) == 0)
        arguments.push_back("--remove-orphans");
    Core::LocalProcess::Options options;
    options.timeout = std::chrono::minutes(5);
    options.workingDirectory = directory.string();
    const auto result = Core::LocalProcess::Run(Tool("docker"), arguments, options);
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
