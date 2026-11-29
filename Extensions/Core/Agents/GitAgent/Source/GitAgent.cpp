#include "GitAgent.h"
#include "Core/NovaLog.h"
#include "Core/ExtensionRegistry.h"
#include "ExtensionSpecific/IPackageManagerAgent.h"
#include "Utils/LocalProcess.h"
#include <algorithm>
#include <chrono>
#include <cctype>
#include <filesystem>
#include <iomanip>
#include <sstream>
#include <thread>

namespace Core {

namespace {

bool IsSafeGitHttpsUrl(const std::string& value) {
    if (value.rfind("https://", 0) != 0 || value.size() <= 8) {
        return false;
    }
    for (const unsigned char character : value) {
        if (!(std::isalnum(character) || character == ':' || character == '/' ||
              character == '.' || character == '-' || character == '_')) {
            return false;
        }
    }
    return true;
}

bool IsSafeGitRef(const std::string& value) {
    if (value.empty() || value.front() == '-' || value.find("..") != std::string::npos) {
        return false;
    }
    for (const unsigned char character : value) {
        if (!(std::isalnum(character) || character == '/' || character == '.' ||
              character == '-' || character == '_')) {
            return false;
        }
    }
    return true;
}

bool IsSafeAbsoluteDestination(const std::string& value) {
    if (value.empty() || value.size() > 4096 || value.find('\0') != std::string::npos) {
        return false;
    }

    // ContentForge hands us an absolute runtime cache location.  Unix uses
    // /var/..., while Windows uses a drive-qualified path such as E:\\....
    // `std::filesystem` validates both forms for the active platform.
    try {
        const auto destination = std::filesystem::u8path(value);
        return destination.is_absolute() &&
            std::none_of(destination.begin(), destination.end(), [](const auto& component) { return component == ".."; });
    } catch (const std::filesystem::filesystem_error&) {
        return false;
    }
}

} // namespace

GitAgentModule::GitAgentModule() = default;
GitAgentModule::~GitAgentModule() {
    ShutdownModule();
}

void GitAgentModule::StartupModule() {
    std::lock_guard<std::mutex> lock(OperationMutex_);
    Stopping_ = false;
    NOVA_LOG("GitAgent starting up...", LogType::Log);
}

void GitAgentModule::ShutdownModule() {
    std::lock_guard<std::mutex> lock(OperationMutex_);
    Stopping_ = true;
    if (Worker_.joinable()) {
        Worker_.join();
    }
}

bool GitAgentModule::StartOperation(std::function<void()> operation) {
    std::lock_guard<std::mutex> lock(OperationMutex_);
    if (Stopping_ || Busy_) {
        return false;
    }
    if (Worker_.joinable()) {
        Worker_.join();
    }
    Busy_ = true;
    try {
        Worker_ = std::thread([this, operation = std::move(operation)] {
            try {
                operation();
            } catch (...) {
                NOVA_LOG("[GitAgent] The Git operation could not complete.", LogType::Warning);
            }
            Busy_ = false;
        });
    } catch (...) {
        Busy_ = false;
        return false;
    }
    return true;
}

void GitAgentModule::AddLog(const std::string& message) {
    std::lock_guard<std::mutex> lock(ProgressMutex_);
    auto now = std::chrono::system_clock::now();
    auto time = std::chrono::system_clock::to_time_t(now);
    std::tm tm_struct;
#if defined(_WIN32)
    localtime_s(&tm_struct, &time);
#else
    localtime_r(&time, &tm_struct);
#endif
    std::ostringstream oss;
    oss << std::put_time(&tm_struct, "%H:%M:%S");
    
    std::string display;
    const auto sample = std::string_view(message).substr(0, 4096);
    for (const unsigned char value : sample) {
        if (value >= 0x20 || value == '\n' || value == '\r' || value == '\t') {
            display.push_back(static_cast<char>(value));
        }
    }
    Logs_.push_back({oss.str(), std::move(display)});
    if (Logs_.size() > 40) {
        Logs_.erase(Logs_.begin());
    }
}

CanvasMenuActionResult GitAgentModule::OnMenuAction(const CanvasMenuActionRequest& request) {
    CanvasMenuActionResult result;
    bool started = false;

    if (request.ActionId == "git.action.check_version") {
        started = StartOperation([this] {
            std::string output;
            RunGit({"--version"}, {}, output);
        });
    } else if (request.ActionId == "git.action.clone") {
        std::string url;
        std::string destination;
        std::string branch;

        auto urlIt = request.ContextValues.find("repo_url");
        if (urlIt != request.ContextValues.end()) url = urlIt->second;
        auto destIt = request.ContextValues.find("repo_destination");
        if (destIt != request.ContextValues.end()) destination = destIt->second;
        auto branchIt = request.ContextValues.find("repo_branch");
        if (branchIt != request.ContextValues.end()) branch = branchIt->second;

        if (!url.empty() && !destination.empty()) {
            started = StartOperation([this, url, destination, branch] {
                Clone(url, destination, branch);
            });
        } else {
            result.Success = false;
            result.ErrorMessage = "Repository URL and destination are required.";
            return result;
        }
    } else if (request.ActionId == "git.action.pull") {
        std::string repoPath = ".";
        auto pathIt = request.ContextValues.find("repo_path");
        if (pathIt != request.ContextValues.end() && !pathIt->second.empty()) {
            repoPath = pathIt->second;
        }

        started = StartOperation([this, repoPath] {
            Pull(repoPath);
        });
    } else {
        result.Success = false;
        result.ErrorMessage = "Unknown Git action.";
        return result;
    }

    result.Success = started;
    if (started) {
        result.NavigateToMenuId = "gitagent::git_progress";
    } else {
        result.ErrorMessage = "Git is busy or unavailable.";
    }
    return result;
}

Core::RequirementResolver::CoreRequirementResolveResult GitAgentModule::Resolve(const Core::RequirementResolver::CoreRequirementResolveRequest& request) {
    Core::RequirementResolver::CoreRequirementResolveResult result;
    Core::RequirementResolver::CoreRequirementResolvedOption option;
    result.Success = ReadCanvasLiveField(request.RequirementKey, option.Value);
    if (result.Success) {
        result.Options.push_back(std::move(option));
    }

    return result;
}

bool GitAgentModule::ReadCanvasLiveField(const std::string& key, std::string& value) const {
    if (key != "git.logs") {
        return false;
    }
    std::lock_guard<std::mutex> lock(ProgressMutex_);
    value.clear();
    for (const auto& log : Logs_) {
        value += "[" + log.Timestamp + "] " + log.Message + "\n";
    }
    return true;
}

bool GitAgentModule::IsInstalled() const {
    return LocalProcess::Run("git", {"--version"}).exitCode == 0;
}

bool GitAgentModule::Install(std::function<void(const std::string&)> onProgress) {
    if (IsInstalled()) {
        if (onProgress) onProgress("Git is already installed.");
        return true;
    }

    auto pmAgent = dynamic_cast<IPackageManagerAgent*>(Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("packagemanageragent"));
    if (!pmAgent) return false;

    AddLog("Requesting Git installation via PackageManagerAgent...");
    return pmAgent->InstallPackage("git");
}

bool GitAgentModule::Uninstall() {
    auto pmAgent = dynamic_cast<IPackageManagerAgent*>(Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("packagemanageragent"));
    if (!pmAgent) return false;

    AddLog("Requesting Git uninstallation via PackageManagerAgent...");
    return pmAgent->UninstallPackage("git");
}

bool GitAgentModule::RunCommand(const std::string& command, std::string& outOutput) {
    if (command == "--version") {
        return RunGit({"--version"}, {}, outOutput);
    }
    outOutput = "Use a structured Git operation.";
    return false;
}

bool GitAgentModule::RunGit(const std::vector<std::string>& arguments, const std::string& workingDirectory, std::string& outOutput) {
    LocalProcess::Options options;
    options.workingDirectory = workingDirectory;
    options.timeout = std::chrono::minutes(10);
    options.cancellation = &Stopping_;
    auto result = LocalProcess::Run("git", arguments, options);
    outOutput = std::move(result.output);
    if (!outOutput.empty()) {
        AddLog(outOutput);
    }
    if (!result.error.empty()) {
        AddLog(result.error);
    }
    return result.exitCode == 0;
}

bool GitAgentModule::Configure(const std::string& configKey, const std::string& configValue) {
    std::string output;
    return RunGit({"config", "--global", "--", configKey, configValue}, {}, output);
}

bool GitAgentModule::Clone(const std::string& url, const std::string& destination, const std::string& branch) {
    if (!IsSafeGitHttpsUrl(url) || !IsSafeAbsoluteDestination(destination) ||
        (!branch.empty() && !IsSafeGitRef(branch))) {
        AddLog("Rejected an invalid Git clone declaration.");
        return false;
    }
    std::vector<std::string> arguments = {"clone", "--depth", "1"};
    if (!branch.empty()) {
        arguments.insert(arguments.end(), {"--branch", branch});
    }
    arguments.insert(arguments.end(), {"--", url, destination});
    std::string output;
    return RunGit(arguments, {}, output);
}

bool GitAgentModule::Pull(const std::string& repoPath) {
    std::string output;
    return RunGit({"pull"}, repoPath, output);
}

bool GitAgentModule::Push(const std::string& repoPath, const std::string& message) {
    std::string output;
    if (!RunGit({"add", "--", "."}, repoPath, output)) return false;
    if (!RunGit({"commit", "-m", message}, repoPath, output)) return false;
    return RunGit({"push"}, repoPath, output);
}

std::string GitAgentModule::GetCurrentBranch(const std::string& repoPath) {
    std::string output;
    if (!RunGit({"rev-parse", "--abbrev-ref", "HEAD"}, repoPath, output)) return {};
    output.erase(std::remove(output.begin(), output.end(), '\n'), output.end());
    output.erase(std::remove(output.begin(), output.end(), '\r'), output.end());
    return output;
}

std::string GitAgentModule::GetCurrentRevision(const std::string& repoPath) {
    std::string output;
    if (!RunGit({"rev-parse", "HEAD"}, repoPath, output)) return {};
    output.erase(std::remove(output.begin(), output.end(), '\n'), output.end());
    output.erase(std::remove(output.begin(), output.end(), '\r'), output.end());
    return output;
}

bool GitAgentModule::IsRepo(const std::string& path) {
    std::string output;
    return RunGit({"rev-parse", "--is-inside-work-tree"}, path, output);
}

} // namespace Core

NOVA_DECLARE_MODULE_FACTORY(GITAGENT_API, Core::GitAgentModule)

extern "C" bool GitAgent_Resolve(const void* requestPtr, void* resultPtr) {
    auto* instance = Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("gitagent");
    if (!instance) return false;
    auto* agent = dynamic_cast<Core::GitAgentModule*>(instance);
    if (!agent) return false;
    return Core::RequirementResolver::DispatchResolveRequest(requestPtr, resultPtr, [&](const auto& req) {
        return agent->Resolve(req);
    });
}
