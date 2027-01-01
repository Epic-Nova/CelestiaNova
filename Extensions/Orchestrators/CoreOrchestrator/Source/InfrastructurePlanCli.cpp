#include "Utils/CanvasTerminal.h"
#include "CoreOrchestrator.h"

#include "Core/ExtensionRegistry.h"
#include "Core/ProgressTracker.h"

#include <array>
#include <fstream>
#include "json.hpp"
#include <cstdlib>
#include <filesystem>
#include <iostream>
#include <map>
#include <stdexcept>
#include <string_view>
#include <utility>

#if defined(_WIN32)
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#else
#include <cerrno>
#include <cstdio>
#include <fcntl.h>
#include <memory>
#include <spawn.h>
#include <sys/wait.h>
#include <unistd.h>
#if defined(__APPLE__)
#include <crt_externs.h>
#else
extern char** environ;
#endif
#endif

namespace {
namespace fs = std::filesystem;
constexpr std::string_view Owner = "coreorchestrator";
constexpr std::string_view Operation = "infrastructure-plan-v2";

struct Command {
    std::string_view flag;
    std::string_view action;
    std::string_view description;
    bool hasPlan = false;
    bool hasOffering = false;
};

constexpr std::array Commands{
    Command{"create-infrastructure-plan", "create", "Create a new catalog-pinned .infraboot plan without deploying it.", true},
    Command{"validate-infrastructure-plan", "validate", "Validate a version 2 infrastructure plan against an independently selected catalog.", true},
    Command{"apply-infrastructure-plan", "apply", "Apply a validated version 2 infrastructure plan on the local container host.", true},
    Command{"stage-infrastructure-shipping", "stage-remote", "Stage approved Celestia Shipping for one remote native offering.", true, true},
    Command{"apply-development-infrastructure", "apply-dev", "Start the provisioned isolated Development sandbox."},
    Command{"infrastructure-bootstrap", "bootstrap", "Provision protected local infrastructure state."},
    Command{"infrastructure-status", "status", "Show the local infrastructure containers."},
    Command{"infrastructure-stop", "stop", "Stop the local infrastructure containers and keep the volumes."},
    Command{"infrastructure-check", "check", "Validate the owned local container deployment configuration."},
    Command{"infrastructure-smoke", "smoke", "Run the local workload integration probe."},
    Command{"infrastructure-migrate-dev-bindings", "migrate-binds", "Move existing local Dev container mounts to the packaged Celestia assets."},
};

bool SafeArgument(const std::string& value, std::size_t maximum) {
    return !value.empty() && value.size() <= maximum
        && value.find_first_of(std::string_view("\0\r\n", 3)) == std::string::npos;
}

#if defined(_WIN32)
std::wstring Wide(const std::string& value) {
    const int count = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, value.data(),
                                         static_cast<int>(value.size()), nullptr, 0);
    if (count <= 0) throw std::runtime_error("Invalid UTF-8 process argument.");
    std::wstring result(count, L'\0');
    if (!MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, value.data(), static_cast<int>(value.size()), result.data(), count)) {
        throw std::runtime_error("Invalid UTF-8 process argument.");
    }
    return result;
}

std::wstring Quote(const std::wstring& value) {
    std::wstring result(1, L'"');
    std::size_t slashes = 0;
    for (const auto ch : value) {
        if (ch == L'\\') {
            ++slashes;
            continue;
        }
        result.append(ch == L'"' ? slashes * 2 + 1 : slashes, L'\\');
        slashes = 0;
        result.push_back(ch);
    }
    result.append(slashes * 2, L'\\');
    result.push_back(L'"');
    return result;
}

bool ExecuteNode(std::vector<std::string> arguments) {
    std::wstring search(32768, L'\0');
    const auto size = GetEnvironmentVariableW(L"PATH", search.data(), static_cast<DWORD>(search.size()));
    if (size == 0 || size >= search.size()) return false;
    std::wstring executable(32768, L'\0');
    const auto found = SearchPathW(search.c_str(), L"node.exe", nullptr, static_cast<DWORD>(executable.size()), executable.data(), nullptr);
    if (found == 0 || found >= executable.size()) return false;
    executable.resize(found);
    auto commandLine = Quote(executable);
    for (const auto& argument : arguments) commandLine += L" " + Quote(Wide(argument));
    if (commandLine.size() >= 32767) return false;
    STARTUPINFOW startup{};
    startup.cb = sizeof(startup);
    startup.dwFlags = STARTF_USESTDHANDLES;
    startup.hStdInput = GetStdHandle(STD_INPUT_HANDLE);
    startup.hStdOutput = GetStdHandle(STD_OUTPUT_HANDLE);
    startup.hStdError = GetStdHandle(STD_ERROR_HANDLE);
    PROCESS_INFORMATION child{};
    if (!CreateProcessW(executable.c_str(), commandLine.data(), nullptr, nullptr, TRUE, 0, nullptr, nullptr, &startup, &child)) return false;
    CloseHandle(child.hThread);
    DWORD code = 1;
    const bool success = WaitForSingleObject(child.hProcess, INFINITE) == WAIT_OBJECT_0
        && GetExitCodeProcess(child.hProcess, &code) && code == 0;
    CloseHandle(child.hProcess);
    return success;
}
#else
int ExecuteChild(std::vector<std::string> arguments, posix_spawn_file_actions_t* actions = nullptr) {
    std::vector<char*> argv;
    for (auto& arg : arguments) argv.push_back(arg.data());
    argv.push_back(nullptr);
    pid_t child{};
#if defined(__APPLE__)
    auto** environment = *_NSGetEnviron();
#else
    auto** environment = environ;
#endif
    if (posix_spawnp(&child, argv.front(), actions, nullptr, argv.data(), environment) != 0) return -1;
    int status{};
    while (waitpid(child, &status, 0) < 0) {
        if (errno != EINTR) return -1;
    }
    return WIFEXITED(status) ? WEXITSTATUS(status) : -1;
}

// Owner checks emit a bounded, value-free diagnostic on stdout. Never
// render stderr, which can include paths, stack traces or configuration.
std::string CheckOwner(const fs::path& script, const std::string& workspace,
                       const std::string& file) {
    constexpr auto failure = "Plan check unavailable. Check Node.js 22+ and rebuild the client.";
    std::unique_ptr<std::FILE, decltype(&std::fclose)> output(std::tmpfile(), &std::fclose);
    if (!output) return "Cannot create a temporary plan check file. Check TMPDIR.";
    posix_spawn_file_actions_t actions;
    if (posix_spawn_file_actions_init(&actions) != 0) return failure;
    const auto cleanup = [](posix_spawn_file_actions_t* a) { posix_spawn_file_actions_destroy(a); };
    const std::unique_ptr<posix_spawn_file_actions_t, decltype(cleanup)> guard(&actions, cleanup);
    if (posix_spawn_file_actions_adddup2(&actions, fileno(output.get()), STDOUT_FILENO) != 0 ||
        posix_spawn_file_actions_addopen(&actions, STDERR_FILENO, "/dev/null", O_WRONLY, 0) != 0)
        return failure;
    const int status = ExecuteChild({"node", script.string(), workspace, "owner-check", file, "owner"}, &actions);
    std::rewind(output.get());
    std::array<char, 1024> buf{};
    const auto length = std::fread(buf.data(), 1, buf.size(), output.get());
    if (!length || length == buf.size() || buf[length - 1] != '\n') return failure;
    const std::string line(buf.data(), length - 1);
    for (unsigned char ch : line) if (ch < 32 || ch > 126) return failure;
    if (status == 0 && line.rfind("Plan validated. ", 0) == 0) return line;
    if (status == 1 && line.rfind("Plan rejected. ", 0) == 0) return line;
    return failure;
}

bool ExecuteNode(std::vector<std::string> arguments) {
    arguments.insert(arguments.begin(), "node");
    return ExecuteChild(std::move(arguments)) == 0;
}
#endif

void Report(std::string phase, int percent, bool active, bool failed = false) {
    Core::ProgressTracker::Publish({std::string(Operation), std::string(Owner), std::move(phase), percent, active, failed});
}
} // namespace

std::vector<Core::FExtensionCliArgDescriptor> CoreOrchestratorModule::GetCliArgDescriptors() const {
    std::vector<Core::FExtensionCliArgDescriptor> descriptors{
        {"describe-infrastructure-offering", "Describe the local parameters for a published offering.", true},
        {"infrastructure-workspace", "Select an absolute local operator workspace.", true},
        {"infrastructure-catalog-base", "Select the independently trusted infrastructure catalog origin.", true},
        {"infrastructure-offerings", "Plan selected offerings as CSV. Use id@target@native for a native placement.", true},
        {"infrastructure-offering", "Select the catalog offering for remote Shipping staging.", true},
    };
    for (const auto& command : Commands) {
        descriptors.push_back({std::string(command.flag), std::string(command.description), command.hasPlan});
    }
    return descriptors;
}

void CoreOrchestratorModule::ApplyCliArgs(const std::vector<Core::FExtensionCliArg>& args) {
    try {
        std::cout.flush();
        std::cerr.flush();
        std::map<std::string, std::string, std::less<>> flags;
        for (const auto& item : args) {
            if (!flags.emplace(item.Flag, item.Value).second) throw std::runtime_error("Repeated infrastructure CLI argument.");
        }
        const auto descriptor = fs::canonical(Core::ExtensionRegistry::Instance().GetExtensionDescriptorPath(std::string(Owner)));
        const auto script = descriptor.parent_path() / "Content/InfrastructureBoot/scripts/control.mjs";
        if (!fs::is_regular_file(script)) throw std::runtime_error("The packaged infrastructure executor is unavailable.");

        if (const auto offering = flags.find("describe-infrastructure-offering"); offering != flags.end()) {
            if (flags.size() != 1 || !SafeArgument(offering->second, 128)) throw std::runtime_error("Specify exactly one offering identifier.");
            const auto package = descriptor.parent_path().parent_path().parent_path().parent_path();
            if (!ExecuteNode({script.string(), package.string(), "describe-parameters", offering->second})) {
                throw std::runtime_error("Celestia could not describe this infrastructure offering.");
            }
            Report("Infrastructure offering described.", 100, false);
            return;
        }

        const Command* selected = nullptr;
        for (const auto& command : Commands) {
            if (flags.find(command.flag) == flags.end()) continue;
            if (selected) throw std::runtime_error("Select one infrastructure action.");
            selected = &command;
        }
        if (!selected) throw std::runtime_error("Select one infrastructure action.");
        const auto workspace = flags.find("infrastructure-workspace");
        const auto* configured = std::getenv("INFRA_CELESTIA_WORKSPACE");
        const std::string location = workspace != flags.end() ? workspace->second : configured ? configured : "";
        if (!SafeArgument(location, 4096) || !fs::u8path(location).is_absolute() || !fs::is_directory(fs::u8path(location))) {
            throw std::runtime_error("Select an existing absolute infrastructure operator workspace.");
        }
        std::vector<std::string> arguments{script.string(), location, std::string(selected->action)};
        const auto catalog = flags.find("infrastructure-catalog-base");
        if (selected->hasPlan) {
            const auto& plan = flags.find(selected->flag)->second;
            if (catalog == flags.end() || !SafeArgument(catalog->second, 2048) || !SafeArgument(plan, 4096)
                || !fs::u8path(plan).is_absolute() || fs::u8path(plan).extension() != ".infraboot") {
                throw std::runtime_error("Select an absolute .infraboot file and an independent catalog origin.");
            }
            arguments.push_back(plan);
            arguments.push_back(catalog->second);
        } else if (catalog != flags.end()) {
            throw std::runtime_error("The selected infrastructure action does not use a catalog origin.");
        }
        if (const auto items = flags.find("infrastructure-offerings"); items != flags.end()) {
            if (selected->action != "create" || !SafeArgument(items->second, 4096))
                throw std::runtime_error("Select offerings only during plan creation.");
            arguments.push_back(items->second);
        }
        const auto offering = flags.find("infrastructure-offering");
        if (selected->hasOffering) {
            if (offering == flags.end() || !SafeArgument(offering->second, 48)) {
                throw std::runtime_error("Select one catalog offering for remote Shipping staging.");
            }
            arguments.push_back(offering->second);
        } else if (offering != flags.end()) {
            throw std::runtime_error("The selected infrastructure action does not use an offering selector.");
        }
        Report("Running the selected infrastructure action.", 1, true);
        if (!ExecuteNode(std::move(arguments))) throw std::runtime_error("Celestia infrastructure action did not complete.");
        Report("Infrastructure action completed.", 100, false);
    } catch (const std::exception& error) {
        std::cerr << "CelestiaNova: " << error.what() << '\n';
        Report("Infrastructure action failed.", 100, false, true);
    }
}

namespace {
std::string InteractivePlan(bool create, const std::string& workspace, const std::string& planFile,
                            const std::string& catalog, const std::string& offerings) {
    try {
        if (!SafeArgument(workspace, 4096) || !SafeArgument(planFile, 4096) || !SafeArgument(catalog, 2048) ||
            (!offerings.empty() && !SafeArgument(offerings, 4096)) || !fs::u8path(workspace).is_absolute() ||
            !fs::is_directory(fs::u8path(workspace)) || !fs::u8path(planFile).is_absolute() ||
            fs::u8path(planFile).extension() != ".infraboot")
            return "Use absolute workspace and .infraboot paths and a catalog origin or local.";
        const auto descriptor = fs::canonical(Core::ExtensionRegistry::Instance().GetExtensionDescriptorPath(std::string(Owner)));
        const auto script = descriptor.parent_path() / "Content/InfrastructureBoot/scripts/control.mjs";
#if !defined(_WIN32)
        if (!create && catalog == "owner") return CheckOwner(script, workspace, planFile);
#endif
        std::vector<std::string> arguments{script.string(), workspace, create ? "canvas-create" : "canvas-validate", planFile, catalog};
        if (!offerings.empty()) arguments.push_back(offerings);
        if (!fs::is_regular_file(script) || !ExecuteNode(std::move(arguments)))
            return "Plan rejected. Check catalog, selected services, output file and Node installation.";
        const auto file = fs::u8path(planFile);
        if (fs::is_symlink(file) || !fs::is_regular_file(file) || fs::file_size(file) > 262144) return "Cannot read plan.";
        std::ifstream input(file);
        const auto plan = nlohmann::json::parse(input);
        std::string result = create ? "Plan saved. " : "Plan validated. ";
        result += std::to_string(plan.at("nodes").size()) + " services, " + std::to_string(plan.at("edges").size()) + " dependencies. ";
        for (const auto& node : plan.at("nodes")) {
            const auto id = node.at("id").get<std::string>();
            if (id.size() > 48 || id.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789-") != std::string::npos)
                return "Invalid service identifier.";
            result += id + " ";
        }
        return result;
    } catch (const std::exception&) {
        return "Cannot inspect infrastructure plan.";
    }
}
} // namespace

std::string CoreOrchestratorModule::PreviewInfrastructurePlan(const std::string& workspace,
        const std::string& planFile, const std::string& catalog) {
    return InteractivePlan(false, workspace, planFile, catalog, {});
}
std::string CoreOrchestratorModule::CreateInfrastructurePlan(const std::string& workspace,
        const std::string& planFile, const std::string& catalog, const std::string& offerings) {
    return InteractivePlan(true, workspace, planFile, catalog, offerings);
}

Core::OwnerSetupResult CoreOrchestratorModule::RunOwnerAction(
        Core::OwnerAction action, const std::string& workspace, const std::string& planFile) {
    using Result = Core::OwnerSetupResult;
#if !defined(_WIN32)
    const bool update = action == Core::OwnerAction::ApplyUpdate;
    if (!isatty(STDIN_FILENO) || !isatty(STDOUT_FILENO) ||
        !SafeArgument(workspace, 4096) || (update ? !planFile.empty() : !SafeArgument(planFile, 4096))) return Result::Failed;
    try {
        const auto folder = fs::u8path(workspace);
        if (!folder.is_absolute() || !fs::is_directory(folder) || fs::canonical(folder) != folder) return Result::Failed;
        if (!update) {
            const auto plan = fs::u8path(planFile);
            if (!plan.is_absolute() || plan.extension() != ".infraboot" || !fs::is_regular_file(plan) ||
                fs::canonical(plan) != plan || fs::file_size(plan) > 262144) return Result::Failed;
        }
        const auto descriptor = fs::canonical(Core::ExtensionRegistry::Instance().GetExtensionDescriptorPath(std::string(Owner)));
        const auto script = descriptor.parent_path() / "Content/InfrastructureBoot/scripts" /
                            (update ? "owner_update.py" : "owner_launcher.py");
        if (!fs::is_regular_file(script) || fs::canonical(script) != script) return Result::Failed;
        // Inherit the restored terminal for OpenSSH/FIDO prompts. Neither a
        // shell nor a command from the imported document is involved.
        const auto* language = Core::CanvasGerman() ? "de" : "en";
        std::vector<std::string> command{"python3", "-B", "-E", "-s", script.string()};
        if (update) {
            command.insert(command.end(), {"--canvas", "--language", language, "--workspace", workspace});
        } else {
            const auto* option = action == Core::OwnerAction::SetupServer ? "--setup" :
                                 action == Core::OwnerAction::PinGit ? "--pin-git" : "--prepare-files";
            command.insert(command.end(), {workspace, "--canvas", "--language", language, option, planFile});
        }
        const int status = ExecuteChild(std::move(command));
        if (status == 0) return Result::Completed;
        if (status == 2) return Result::Cancelled;
    } catch (const std::exception&) {
        return Result::Failed;
    }
#endif
    return Result::Failed;
}
