#include "PHPAgent.h"
#include "Core/ExtensionRegistry.h"
#include "Core/NovaLog.h"
#include "Core/ProgressTracker.h"
#include "ExtensionSpecific/IPackageManagerAgent.h"
#include "PhpProcess.h"
#include <filesystem>
#include <algorithm>
#include <chrono>
#include <iomanip>
#include <iostream>
#include <sstream>
#include <json.hpp>

namespace Core {
namespace {

IPackageManagerAgent* Packages() {
    return dynamic_cast<IPackageManagerAgent*>(
        ExtensionRegistry::Instance().GetLoadedExtensionInstance("packagemanageragent"));
}

std::string ManagedPackage(IPackageManagerAgent& manager) {
    const auto type = manager.GetUnderlyingManagerName();
    if (type == "apt") return "php-cli";
    return type == "brew" || type == "choco" ? "php" : "";
}

std::vector<std::string> ParseArguments(const std::string& source) {
    if (source.size() > 16 * 1024) throw std::invalid_argument("Too many PHP arguments.");
    std::vector<std::string> arguments;
    const auto first = source.find_first_not_of(" \t\r\n");
    if (first == std::string::npos) return arguments;
    if (source[first] == '[') {
        const auto bound = [](int depth, nlohmann::json::parse_event_t, nlohmann::json&) {
            if (depth > 2) throw std::invalid_argument("Use a flat JSON array of PHP arguments.");
            return true;
        };
        const auto parsed = nlohmann::json::parse(source, bound, false);
        if (!parsed.is_array() || parsed.size() > 64) throw std::invalid_argument("Use a flat JSON array of PHP arguments.");
        for (const auto& item : parsed) {
            if (!item.is_string()) throw std::invalid_argument("PHP arguments must be strings.");
            arguments.push_back(item.get<std::string>());
        }
    } else {
        std::istringstream stream(source);
        for (std::string token; stream >> token;) {
            if (arguments.size() >= 64) throw std::invalid_argument("Too many PHP arguments.");
            arguments.push_back(std::move(token));
        }
    }
    return arguments;
}

std::string Trim(std::string value) {
    const auto at = value.find_first_not_of(" \t\r\n");
    if (at == std::string::npos) return {};
    return value.substr(at, value.find_last_not_of(" \t\r\n") - at + 1);
}

} // namespace

PHPAgentModule::PHPAgentModule() = default;
PHPAgentModule::~PHPAgentModule() { StopJob(); }

void PHPAgentModule::StartupModule() {
    std::scoped_lock lock(JobMutex_);
    Stopping_ = false;
}

void PHPAgentModule::ShutdownModule() {
    StopJob();
}

void PHPAgentModule::AddLog(const std::string& message) const {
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
    
    auto safe = message.substr(0, 4096);
    for (auto& character : safe) {
        const auto byte = static_cast<unsigned char>(character);
        if ((byte < 32 && character != '\n' && character != '\t') || byte == 127) character = ' ';
    }
    Logs_.push_back({oss.str(), std::move(safe)});
    if (Logs_.size() > 25) {
        Logs_.erase(Logs_.begin());
    }
}

bool PHPAgentModule::StartJob(std::function<void()> work) {
    std::scoped_lock lock(JobMutex_);
    if (Stopping_ || Busy_) return false;
    if (Worker_.joinable()) Worker_.join();
    Worker_ = std::thread([this, work = std::move(work)] {
        try { work(); } catch (const std::exception&) { AddLog("PHP action could not complete."); }
        std::scoped_lock complete(JobMutex_);
        Busy_ = false;
    });
    Busy_ = true;
    return true;
}

void PHPAgentModule::StopJob() {
    std::thread worker;
    {
        std::scoped_lock lock(JobMutex_);
        Stopping_ = true;
        worker.swap(Worker_);
    }
    if (worker.joinable()) worker.join();
}

CanvasMenuActionResult PHPAgentModule::OnMenuAction(const CanvasMenuActionRequest& request) {
    CanvasMenuActionResult result;
    std::function<void()> work;
    if (request.ActionId == "php.action.check_version") {
        work = [this] { GetPHPVersion(); };
    } else if (request.ActionId == "php.action.install") {
        work = [this] { Install([this](const auto& message) { AddLog(message); }); };
    } else if (request.ActionId == "php.action.confirm_uninstall") {
        result.NavigateToMenuId = "phpagent::php_confirm_remove";
        return result;
    } else if (request.ActionId == "php.action.uninstall") {
        work = [this] { Uninstall(); };
    } else if (request.ActionId == "php.action.run_script") {
        const auto pathIt = request.ContextValues.find("script_path");
        const auto argsIt = request.ContextValues.find("script_args");
        try {
            if (pathIt == request.ContextValues.end() || pathIt->second.empty()) throw std::invalid_argument("Select a local PHP script.");
            auto arguments = ParseArguments(argsIt == request.ContextValues.end() ? "" : argsIt->second);
            work = [this, path = pathIt->second, arguments = std::move(arguments)] { RunScript(path, arguments); };
        } catch (const std::exception& error) {
            result.Success = false;
            result.ErrorMessage = error.what();
            return result;
        }
    } else {
        result.Success = false;
        result.ErrorMessage = "Unknown PHP action.";
        return result;
    }
    result.Success = StartJob(std::move(work));
    if (result.Success) result.NavigateToMenuId = "phpagent::php_progress";
    else result.ErrorMessage = "A PHP action is running or the agent is stopping.";
    return result;
}

bool PHPAgentModule::ReadCanvasLiveField(const std::string& key, std::string& value) const {
    if (key != "php.logs") return false;
    std::scoped_lock lock(ProgressMutex_);
    value.clear();
    for (const auto& log : Logs_) value += "[" + log.Timestamp + "] " + log.Message + "\n";
    return true;
}

Core::RequirementResolver::CoreRequirementResolveResult PHPAgentModule::Resolve(const Core::RequirementResolver::CoreRequirementResolveRequest& request) {
    Core::RequirementResolver::CoreRequirementResolveResult result;
    Core::RequirementResolver::CoreRequirementResolvedOption option;
    result.Success = ReadCanvasLiveField(request.RequirementKey, option.Value);
    if (result.Success) result.Options.push_back(std::move(option));
    return result;
}

std::string PHPAgentModule::GetPHPVersion() const {
    const auto result = PhpProcess::Run({"-v"});
    AddLog(result.output);
    return result.exitCode == 0 ? result.output : std::string{};
}

bool PHPAgentModule::IsExtensionLoaded(const std::string& extName) const {
    if (extName.empty() || extName.size() > 64) return false;
    const auto result = PhpProcess::Run({"-m"});
    if (result.exitCode != 0) return false;
    std::istringstream stream(result.output);
    for (std::string module; std::getline(stream, module);) {
        if (Trim(module) == extName) return true;
    }
    return false;
}

bool PHPAgentModule::RunScript(const std::string& scriptPath, const std::vector<std::string>& args) const {
    std::error_code error;
    if (scriptPath.empty() || scriptPath.size() > 4096 || scriptPath.find('\0') != std::string::npos) {
        AddLog("Select a local PHP script.");
        return false;
    }
    const auto path = std::filesystem::canonical(std::filesystem::u8path(scriptPath), error);
    if (error || !std::filesystem::is_regular_file(path, error)) {
        AddLog("Select an existing local PHP script file.");
        return false;
    }
    std::vector<std::string> arguments{"-f", path.u8string(), "--"};
    arguments.insert(arguments.end(), args.begin(), args.end());
    const auto result = PhpProcess::Run(arguments);
    if (!result.output.empty()) AddLog(result.output);
    AddLog("PHP exited with status " + std::to_string(result.exitCode) + ".");
    return result.exitCode == 0;
}

std::string PHPAgentModule::GetIniPath() const {
    const auto result = PhpProcess::Run({"-r", "echo php_ini_loaded_file() ?: '';"});
    return result.exitCode == 0 ? Trim(result.output) : std::string{};
}

bool PHPAgentModule::IsInstalled() const {
    const auto result = PhpProcess::Run({"-v"});
    return result.exitCode == 0 && result.output.find("PHP ") != std::string::npos;
}

bool PHPAgentModule::Install(std::function<void(const std::string&)> onProgress) {
    auto report = [&](const std::string& phase) { if (onProgress) onProgress(phase); };
    if (IsInstalled()) {
        report("PHP is already available.");
        return true;
    }
    auto* manager = Packages();
    const auto package = manager ? ManagedPackage(*manager) : std::string{};
    if (package.empty()) {
        report("No supported package manager is available.");
        return false;
    }
    report("Installing the managed PHP package " + package + ".");
    if (!manager->IsPackageInstalled(package) && !manager->InstallPackage(package)) {
        report("The package manager could not install PHP.");
        return false;
    }
    if (!IsInstalled()) {
        report("The package is installed. PHP is not on this process's PATH.");
        return false;
    }
    report("PHP is ready.");
    return true;
}

bool PHPAgentModule::Uninstall() {
    auto* manager = Packages();
    const auto package = manager ? ManagedPackage(*manager) : std::string{};
    if (package.empty() || !manager->IsPackageInstalled(package)) {
        AddLog("No managed PHP package is installed.");
        return false;
    }
    if (!manager->UninstallPackage(package)) {
        AddLog("The package manager could not remove the managed PHP package.");
        return false;
    }
    AddLog(IsInstalled() ? "Managed package removed. A separate PHP runtime is still available." : "Managed PHP package removed.");
    return true;
}

bool PHPAgentModule::RunCommand(const std::string& command, std::string& outOutput) {
    try {
        auto arguments = ParseArguments(command);
        if (!arguments.empty() && arguments.front() == "php") arguments.erase(arguments.begin());
        const auto result = PhpProcess::Run(arguments);
        outOutput = result.output;
        return result.exitCode == 0;
    } catch (const std::exception& error) {
        outOutput = error.what();
        return false;
    }
}

std::vector<FExtensionCliArgDescriptor> PHPAgentModule::GetCliArgDescriptors() const {
    return {{"php-version", "Report the installed PHP CLI version.", false},
        {"php-install", "Install the PHP runtime with the configured platform package manager.", false},
        {"php-uninstall", "Remove the managed PHP package.", false},
        {"php-script", "Run the explicitly selected local PHP script.", true},
        {"php-script-arguments", "Pass a flat JSON array of script arguments.", true}};
}

void PHPAgentModule::ApplyCliArgs(const std::vector<FExtensionCliArg>& args) {
    if (args.empty()) return;
    bool success = false;
    std::string report;
    const auto script = std::find_if(args.begin(), args.end(), [](const auto& arg) { return arg.Flag == "php-script"; });
    const auto scriptArgs = std::find_if(args.begin(), args.end(), [](const auto& arg) { return arg.Flag == "php-script-arguments"; });
    if (script != args.end() && (args.size() == 1 || (args.size() == 2 && scriptArgs != args.end()))) {
        try {
            success = RunScript(script->Value, ParseArguments(scriptArgs == args.end() ? "" : scriptArgs->Value));
            ReadCanvasLiveField("php.logs", report);
        } catch (const std::exception& error) {
            report = error.what();
        }
    } else if (args.size() != 1) {
        report = "Choose one PHP command.";
    } else if (args.front().Flag == "php-version") {
        report = GetPHPVersion();
        success = !report.empty();
        if (!success) report = "PHP CLI is unavailable.";
    } else if (args.front().Flag == "php-install") {
        success = Install([&](const auto& phase) { report = phase; });
    } else if (args.front().Flag == "php-uninstall") {
        success = Uninstall();
        ReadCanvasLiveField("php.logs", report);
    }
    std::cout << report << '\n';
    ProgressTracker::Publish({"php-runtime", "phpagent", success ? "PHP operation completed" : "PHP operation failed",
        100, false, !success});
}

bool PHPAgentModule::Configure(const std::string&, const std::string&) {
    return false;
}

} // namespace Core

extern "C" bool PHPAgent_Resolve(const void* requestPtr, void* resultPtr) {
    auto* instance = Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("phpagent");
    if (!instance) return false;
    auto* agent = dynamic_cast<Core::PHPAgentModule*>(instance);
    if (!agent) return false;
    return Core::RequirementResolver::DispatchResolveRequest(requestPtr, resultPtr, [&](const auto& req) {
        return agent->Resolve(req);
    });
}
