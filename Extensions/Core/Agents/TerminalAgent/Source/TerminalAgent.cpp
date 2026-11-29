#include "TerminalAgent.h"

#include "Core/NovaLog.h"
#include "Core/ExtensionRegistry.h"

#include "Utils/LocalProcess.h"

#include <cctype>
#include <string_view>
#include <utility>

namespace {

constexpr std::size_t MaximumActiveCommands = 16;
constexpr std::size_t MaximumHistoryBytes = 50'000;
constexpr auto CommandTimeout = std::chrono::minutes(30);

Core::LocalProcess::Options ProcessOptions(const CoreTerminal::TerminalCommandRequest& request) {
    Core::LocalProcess::Options options;
    options.workingDirectory = request.workingDirectory;
    options.timeout = CommandTimeout;
    options.outputLimit = 1024 * 1024;
    return options;
}

CoreTerminal::TerminalCommandResult CommandResult(Core::LocalProcess::Result result) {
    return {result.exitCode, std::move(result.output), std::move(result.error), false};
}

bool IsSafeRemoteHost(const std::string& value) {
    if (value.empty()) {
        return false;
    }
    for (const unsigned char character : value) {
        if (!(std::isalnum(character) || character == '.' || character == '-' || character == '_')) {
            return false;
        }
    }
    return true;
}

bool IsSafeRemoteUser(const std::string& value) {
    if (value.empty()) {
        return false;
    }
    for (const unsigned char character : value) {
        if (!(std::isalnum(character) || character == '-' || character == '_')) {
            return false;
        }
    }
    return true;
}

bool IsSafeCommandPath(const std::string& value) {
    return !value.empty() && value.find_first_of("\"\r\n") == std::string::npos;
}

bool IsSafeRemoteDirectory(const std::string& value) {
    if (value.empty() || value.front() != '/') {
        return false;
    }
    for (const unsigned char character : value) {
        if (!(std::isalnum(character) || character == '/' || character == '-' || character == '_' || character == '.')) {
            return false;
        }
    }
    return value.find("..") == std::string::npos;
}

std::string Base64Encode(const std::string& value) {
    static constexpr char alphabet[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    std::string encoded;
    encoded.reserve(((value.size() + 2) / 3) * 4);
    for (std::size_t index = 0; index < value.size(); index += 3) {
        const auto first = static_cast<unsigned char>(value[index]);
        const auto second = index + 1 < value.size() ? static_cast<unsigned char>(value[index + 1]) : 0;
        const auto third = index + 2 < value.size() ? static_cast<unsigned char>(value[index + 2]) : 0;
        encoded.push_back(alphabet[first >> 2]);
        encoded.push_back(alphabet[((first & 0x03) << 4) | (second >> 4)]);
        encoded.push_back(index + 1 < value.size() ? alphabet[((second & 0x0F) << 2) | (third >> 6)] : '=');
        encoded.push_back(index + 2 < value.size() ? alphabet[third & 0x3F] : '=');
    }
    return encoded;
}

} // namespace

TerminalAgentModule::TerminalAgentModule() = default;
TerminalAgentModule::~TerminalAgentModule() {
    ShutdownModule();
}

void TerminalAgentModule::StartupModule() {
    std::lock_guard<std::mutex> lock(ProcessMapMutex_);
    if (AcceptingCommands_) {
        return;
    }
    ProcessTicker_ = Core::FTSTicker::GetCoreTicker().AddTicker([this](float) {
        PollProcesses();
        return true;
    }, 0.05f);
    AcceptingCommands_ = true;
    NOVA_LOG("[TerminalAgent] Terminal execution engine ready.", LogType::Log);
}

std::vector<Core::FExtensionCliArgDescriptor> TerminalAgentModule::GetCliArgDescriptors() const {
    std::vector<Core::FExtensionCliArgDescriptor> descriptors;
    
    Core::FExtensionCliArgDescriptor cmdArg;
    cmdArg.Flag = "exec-command";
    cmdArg.Description = "Execute a specific command on startup in the background.";
    cmdArg.RequiresValue = true;
    descriptors.push_back(std::move(cmdArg));

    return descriptors;
}

void TerminalAgentModule::ApplyCliArgs(const std::vector<Core::FExtensionCliArg>& args) {
    for (const auto& arg : args) {
        if (arg.Flag == "exec-command" && !arg.Value.empty()) {
            NOVA_LOG("[TerminalAgent] CLI: Starting the requested background command.", LogType::Log);
            CoreTerminal::TerminalCommandRequest req;
            req.command = arg.Value;
            ExecuteCommandAsync(req, nullptr);
        }
    }
}

void TerminalAgentModule::ShutdownModule() {
    Core::FTSTicker::FDelegateHandle ticker;
    {
        std::lock_guard<std::mutex> lock(ProcessMapMutex_);
        if (!AcceptingCommands_) {
            return;
        }
        AcceptingCommands_ = false;
        ticker = ProcessTicker_;
        for (const auto& entry : ActiveProcesses_) {
            entry.second->ShouldTerminate = true;
        }
    }

    // The ticker can acquire ProcessMapMutex_ and may be delivering a callback.
    Core::FTSTicker::GetCoreTicker().RemoveTicker(ticker);

    decltype(ActiveProcesses_) processes;
    {
        std::lock_guard<std::mutex> lock(ProcessMapMutex_);
        processes.swap(ActiveProcesses_);
        ProcessTicker_ = {};
    }
    for (const auto& entry : processes) {
        entry.second->Thread.join();
    }
}

Core::IPrivilegeEscalationAgent* TerminalAgentModule::GetEscalationAgent() const {
    auto& registry = Core::ExtensionRegistry::Instance();
    auto* instance = registry.GetLoadedExtensionInstance("privilegeescalationagent");
    return dynamic_cast<Core::IPrivilegeEscalationAgent*>(instance);
}

CoreTerminal::TerminalCommandResult TerminalAgentModule::ExecuteCommandSync(const CoreTerminal::TerminalCommandRequest& request) {
    if (request.bRequireEscalation) {
        const auto* escalationAgent = GetEscalationAgent();
        if (!escalationAgent || !escalationAgent->IsElevated()) {
            return {-1, {}, "This operation requires administrator privileges from the operating system.", true};
        }
    }

    auto options = ProcessOptions(request);
    std::string pendingLine;
    const auto reportLine = [&](std::string line) {
        if (!line.empty() && line.back() == '\r') {
            line.pop_back();
        }
        request.onOutputLine(line);
    };
    if (request.onOutputLine) {
        options.onOutput = [&](std::string_view chunk) {
            pendingLine.append(chunk);
            std::size_t start = 0;
            for (auto end = pendingLine.find('\n', start); end != std::string::npos; end = pendingLine.find('\n', start)) {
                reportLine(pendingLine.substr(start, end - start));
                start = end + 1;
            }
            pendingLine.erase(0, start);
        };
    }
    auto result = Core::LocalProcess::RunShell(request.command, options);
    if (request.onOutputLine && !pendingLine.empty() && result.error.empty()) {
        try {
            reportLine(std::move(pendingLine));
        } catch (...) {
            result.exitCode = -1;
            result.error = "The local output receiver could not continue.";
        }
    }
    return CommandResult(std::move(result));
}

Core::CanvasMenuActionResult TerminalAgentModule::OnMenuAction(const Core::CanvasMenuActionRequest& request) {
    Core::CanvasMenuActionResult actionResult;
    
    std::string logMsg = "[TerminalAgent] OnMenuAction: Menu=" + request.MenuId + ", Action=" + request.ActionId;
    NOVA_LOG(logMsg.c_str(), LogType::Log);

    if (request.ActionId == "invoke") {
        // Handle direct invocation from the extensions list
        auto it = request.ContextValues.find("selectedExtension");
        if (it != request.ContextValues.end() && it->second == "terminalagent") {
            actionResult.Success = true;
            actionResult.NavigateToMenuId = "terminal_ui";
            return actionResult;
        }
    }

    const bool terminalMenu = request.MenuId == "terminal_ui" || request.MenuId == "terminalagent::terminal_ui";
    if (terminalMenu && request.ActionId == "execute") {
        std::string commandInput;
        auto it = request.ContextValues.find("commandInput");
        if (it != request.ContextValues.end()) {
            commandInput = it->second;
        }

        if (commandInput.empty()) {
            actionResult.Success = false;
            actionResult.ErrorMessage = "Command input is empty.";
            return actionResult;
        }

        const auto first = commandInput.find_first_not_of(" \t\r\n");
        const auto last = first == std::string::npos ? first : commandInput.find_first_of(" \t\r\n", first);
        const bool bNeedsEscalation = first != std::string::npos && commandInput.substr(first, last - first) == "sudo";
        
        CoreTerminal::TerminalCommandRequest cmdReq;
        cmdReq.command = commandInput;
        cmdReq.bRequireEscalation = bNeedsEscalation;

        if (bNeedsEscalation) {
            auto* escalationAgent = GetEscalationAgent();
            if (!escalationAgent) {
                actionResult.Success = false;
                actionResult.ErrorMessage = "The operating system privilege provider is unavailable.";
                return actionResult;
            }
            if (!escalationAgent->IsElevated()) {
                actionResult.NavigateToMenuId = escalationAgent->GetEscalationMenuId();
                return actionResult;
            }
        }

        AppendHistory("\n> " + commandInput + "\n");
        const auto commandId = ExecuteCommandAsync(cmdReq, [](CoreTerminal::TerminalCommandResult) {
            NOVA_LOG("[TerminalAgent] Local command completed.", LogType::Log);
        });
        if (commandId.empty()) {
            actionResult.Success = false;
            actionResult.ErrorMessage = "No terminal execution slot is available.";
            return actionResult;
        }

        // Clear input field immediately
        actionResult.ConfigUpdates["commandInput"] = "";
        {
            std::lock_guard<std::mutex> lock(HistoryMutex_);
            actionResult.ConfigUpdates["commandHistory"] = CommandHistory_;
        }

        actionResult.Success = true;
    } else {
        // If we didn't handle it, don't return failure here if it might be for another provider
        // but since we are specifically checking IDs, we can return false if it matched none of our patterns
        // but only if it's definitely targeted at us.
        // NOTE: Specific extensions might add their own sub-menus or interaction surfaces here later.
        actionResult.Success = false;
        actionResult.ErrorMessage = "Unhandled action or menu.";
    }

    return actionResult;
}

std::string TerminalAgentModule::ExecuteCommandAsync(const CoreTerminal::TerminalCommandRequest& request,
    std::function<void(CoreTerminal::TerminalCommandResult)> callback) {
    const auto reject = [&](const char* message, bool needsElevation = false) -> std::string {
        if (callback) {
            callback({-1, {}, message, needsElevation});
        }
        return {};
    };
    if (request.bRequireEscalation) {
        const auto* escalationAgent = GetEscalationAgent();
        if (!escalationAgent || !escalationAgent->IsElevated()) {
            return reject("This operation requires administrator privileges from the operating system.", true);
        }
    }

    std::unique_lock<std::mutex> lock(ProcessMapMutex_);
    if (!AcceptingCommands_ || ActiveProcesses_.size() >= MaximumActiveCommands) {
        lock.unlock();
        return reject("No terminal execution slot is available.");
    }

    auto context = std::make_shared<AsyncProcessContext>();
    context->CommandId = "cmd-" + std::to_string(NextCommandId_++);
    context->CompletionCallback = std::move(callback);
    auto options = ProcessOptions(request);
    options.cancellation = &context->ShouldTerminate;
    options.onOutput = [context](std::string_view chunk) {
        std::lock_guard<std::mutex> outputLock(context->BufferMutex);
        context->OutputBuffer.emplace(chunk);
    };
    ActiveProcesses_.emplace(context->CommandId, context);
    try {
        context->Thread = std::thread([context, command = request.command, options = std::move(options)] {
            CoreTerminal::TerminalCommandResult result;
            try {
                result = CommandResult(Core::LocalProcess::RunShell(command, options));
            } catch (...) {
                result.stdErr = "The local process could not complete.";
            }
            std::lock_guard<std::mutex> outputLock(context->BufferMutex);
            context->Result = std::move(result);
            context->Status = context->Result.exitCode == 0 ?
                CoreTerminal::CommandStatus::Completed : CoreTerminal::CommandStatus::Failed;
        });
    } catch (...) {
        callback = std::move(context->CompletionCallback);
        ActiveProcesses_.erase(context->CommandId);
        lock.unlock();
        return reject("A terminal worker could not start.");
    }
    return context->CommandId;
}

void TerminalAgentModule::PollProcesses() {
    std::vector<std::shared_ptr<AsyncProcessContext>> processes;
    {
        std::lock_guard<std::mutex> lock(ProcessMapMutex_);
        if (!AcceptingCommands_) {
            return;
        }
        for (const auto& entry : ActiveProcesses_) {
            processes.push_back(entry.second);
        }
    }

    for (const auto& context : processes) {
        std::queue<std::string> output;
        std::function<void(const std::string&)> stream;
        std::function<void(CoreTerminal::TerminalCommandResult)> complete;
        CoreTerminal::TerminalCommandResult result;
        bool finished = false;
        {
            std::lock_guard<std::mutex> outputLock(context->BufferMutex);
            output.swap(context->OutputBuffer);
            stream = context->StreamCallback;
            finished = context->Status != CoreTerminal::CommandStatus::Running;
            if (finished) {
                complete = std::move(context->CompletionCallback);
                result = std::move(context->Result);
            }
        }
        if (finished) {
            context->Thread.join();
            std::lock_guard<std::mutex> lock(ProcessMapMutex_);
            ActiveProcesses_.erase(context->CommandId);
        }
        while (!output.empty()) {
            AppendHistory(output.front());
            if (stream) {
                try {
                    stream(output.front());
                } catch (...) {
                    NOVA_LOG("[TerminalAgent] Output handler failed.", LogType::Warning);
                }
            }
            output.pop();
        }
        if (finished && !result.stdErr.empty()) {
            AppendHistory("\n" + result.stdErr + "\n");
        }
        if (complete) {
            try {
                complete(std::move(result));
            } catch (...) {
                NOVA_LOG("[TerminalAgent] Completion handler failed.", LogType::Warning);
            }
        }
    }
}

std::string TerminalAgentModule::ExecuteRemoteCommandAsync(const CoreTerminal::RemoteCommandRequest& request,
                                                            std::function<void(CoreTerminal::TerminalCommandResult)> callback) {
    if (!IsSafeRemoteHost(request.host) || !IsSafeRemoteUser(request.user) || request.port == 0 ||
        !IsSafeCommandPath(request.knownHostsFile) || request.command.empty()) {
        if (callback) {
            CoreTerminal::TerminalCommandResult result;
            result.stdErr = "Remote command request contains an invalid host, user, known-hosts path, or command.";
            callback(result);
        }
        return "";
    }

    // The payload is base64 encoded before it crosses the local command shell.
    // It is decoded only on the authenticated remote POSIX host, preventing
    // host/user/path values or shell metacharacters from becoming executable.
    const auto remotePayload = Base64Encode(request.command);
    CoreTerminal::TerminalCommandRequest localRequest;
    localRequest.command = "ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=\"" + request.knownHostsFile +
        "\" -p " + std::to_string(request.port) + " \"" + request.user + "@" + request.host +
        "\" \"echo " + remotePayload + " | base64 -d | sh\"";
    return ExecuteCommandAsync(localRequest, std::move(callback));
}

std::string TerminalAgentModule::UploadDirectoryAsync(const CoreTerminal::RemoteDirectoryUploadRequest& request,
                                                       std::function<void(CoreTerminal::TerminalCommandResult)> callback) {
    if (!IsSafeRemoteHost(request.host) || !IsSafeRemoteUser(request.user) || request.port == 0 ||
        !IsSafeCommandPath(request.knownHostsFile) || !IsSafeCommandPath(request.localDirectory) ||
        !IsSafeRemoteDirectory(request.remoteDirectory)) {
        if (callback) {
            CoreTerminal::TerminalCommandResult result;
            result.stdErr = "Remote directory upload request contains an invalid target or path.";
            callback(result);
        }
        return "";
    }

    // The source is streamed directly to the authenticated target. Secrets are
    // still excluded by ContentForge before this stage, so no .env or key file
    // is uploaded by this primitive.
    CoreTerminal::TerminalCommandRequest localRequest;
    localRequest.command = "tar -C \"" + request.localDirectory + "\" -czf - . | ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=\"" + request.knownHostsFile +
        "\" -p " + std::to_string(request.port) + " \"" + request.user + "@" + request.host +
        "\" \"mkdir -p " + request.remoteDirectory + " && tar -xzf - -C " + request.remoteDirectory + "\"";
    return ExecuteCommandAsync(localRequest, std::move(callback));
}

bool TerminalAgentModule::StreamCommandOutput(const std::string& commandId, std::function<void(const std::string& output)> onData) {
    std::lock_guard<std::mutex> lock(ProcessMapMutex_);
    auto it = ActiveProcesses_.find(commandId);
    if (it != ActiveProcesses_.end()) {
        std::lock_guard<std::mutex> outputLock(it->second->BufferMutex);
        it->second->StreamCallback = std::move(onData);
        return true;
    }
    return false;
}

CoreTerminal::CommandStatusResult TerminalAgentModule::GetCommandStatus(const std::string& commandId) {
    CoreTerminal::CommandStatusResult status;
    status.status = CoreTerminal::CommandStatus::NotFound;
    status.exitCode = -1;

    std::lock_guard<std::mutex> lock(ProcessMapMutex_);
    auto it = ActiveProcesses_.find(commandId);
    if (it != ActiveProcesses_.end()) {
        std::lock_guard<std::mutex> outputLock(it->second->BufferMutex);
        status.status = it->second->Status.load();
        status.exitCode = it->second->Result.exitCode;
    }
    return status;
}

bool TerminalAgentModule::TerminateCommand(const std::string& commandId) {
    NOVA_LOG(("[TerminalAgent] Terminating command: " + commandId).c_str(), LogType::Warning);
    
    std::lock_guard<std::mutex> lock(ProcessMapMutex_);
    auto it = ActiveProcesses_.find(commandId);
    if (it != ActiveProcesses_.end()) {
        it->second->ShouldTerminate = true;
        return true;
    }
    return false;
}

std::string TerminalAgentModule::GetHistory() const {
    std::lock_guard<std::mutex> lock(HistoryMutex_);
    return CommandHistory_;
}

bool TerminalAgentModule::ReadCanvasLiveField(const std::string& key, std::string& value) const {
    if (key != "terminal.history") {
        return false;
    }
    value = GetHistory();
    return true;
}

void TerminalAgentModule::AppendHistory(std::string_view text) {
    std::lock_guard<std::mutex> lock(HistoryMutex_);
    if (text.size() > MaximumHistoryBytes) {
        text.remove_prefix(text.size() - MaximumHistoryBytes);
    }
    for (const unsigned char value : text) {
        if (value >= 0x20 || value == '\n' || value == '\r' || value == '\t') {
            CommandHistory_.push_back(static_cast<char>(value));
        }
    }
    if (CommandHistory_.size() > MaximumHistoryBytes) {
        CommandHistory_.erase(0, CommandHistory_.size() - MaximumHistoryBytes);
    }
}

bool TerminalAgentModule::CheckHostCapability(const std::string& executable) {
    if (executable.empty() || executable.size() > 128 || executable.find_first_not_of(
        "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-.") != std::string::npos ||
        executable.front() == '-') {
        return false;
    }
#ifdef _WIN32
    return Core::LocalProcess::Run("where", {executable}).exitCode == 0;
#else
    return Core::LocalProcess::Run("/bin/sh", {"-c", "command -v -- \"$1\"", "celestia", executable}).exitCode == 0;
#endif
}

#include "Core/RequirementResolver.h"

extern "C" NOVA_EXPORT bool TerminalAgent_ResolveRequirement(const void* requestPtr, void* resultPtr) {
    auto* registry = &Core::ExtensionRegistry::Instance();
    auto* instance = registry->GetLoadedExtensionInstance("terminalagent");
    auto* agent = dynamic_cast<TerminalAgentModule*>(instance);

    if (!agent) {
        return false;
    }

    return Core::RequirementResolver::DispatchResolveRequest(requestPtr, resultPtr, [&](const Core::RequirementResolver::CoreRequirementResolveRequest& request) {
        Core::RequirementResolver::CoreRequirementResolveResult result;
        
        if (request.RequirementKey == "terminal.history") {
            result.Success = true;
            Core::RequirementResolver::CoreRequirementResolvedOption option;
            option.Value = agent->GetHistory();
            option.Label = "Terminal History";
            result.Options.push_back(std::move(option));
        } else {
            result.Success = false;
            result.ErrorCode = "UnsupportedKey";
            result.ErrorMessage = "TerminalAgent does not support requirement key: " + request.RequirementKey;
        }

        return result;
    });
}

NOVA_DECLARE_MODULE_FACTORY(NOVA_EXPORT, TerminalAgentModule)
