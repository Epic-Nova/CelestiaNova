#include "PrivilegeEscalationAgent.h"

#ifdef _WIN32
#include <windows.h>
#else
#include <unistd.h>
#endif

NOVA_DECLARE_MODULE_FACTORY(PRIVILEGEESCALATIONAGENT_API, PrivilegeEscalationAgentModule)

PrivilegeEscalationAgentModule::PrivilegeEscalationAgentModule() = default;
PrivilegeEscalationAgentModule::~PrivilegeEscalationAgentModule() = default;

void PrivilegeEscalationAgentModule::StartupModule() {}

void PrivilegeEscalationAgentModule::ShutdownModule() {}

bool PrivilegeEscalationAgentModule::RunCommand(const std::string&, std::string& outOutput) {
    outOutput = "Use the corresponding local agent or operator terminal for this operation.";
    return false;
}

bool PrivilegeEscalationAgentModule::IsElevated() const {
#ifdef _WIN32
    HANDLE token = nullptr;
    if (!OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &token)) {
        return false;
    }
    TOKEN_ELEVATION elevation{};
    DWORD length = 0;
    const BOOL verified = GetTokenInformation(token, TokenElevation, &elevation, sizeof(elevation), &length);
    CloseHandle(token);
    return verified != FALSE && elevation.TokenIsElevated != 0;
#else
    return geteuid() == 0;
#endif
}

Core::EscalationHandle PrivilegeEscalationAgentModule::GetEscalationHandle() {
    return {IsElevated() ? Core::EEscalationStatus::Authenticated : Core::EEscalationStatus::Pending, {}};
}

std::string PrivilegeEscalationAgentModule::GetElevatedCommandPrefix() const {
#ifdef _WIN32
    return {};
#else
    return IsElevated() ? "" : "sudo -n ";
#endif
}

std::string PrivilegeEscalationAgentModule::GetEscalationMenuId() const {
    return "privilegeescalationagent::escalation_menu";
}

bool PrivilegeEscalationAgentModule::Authenticate(const std::string& credentials) {
    return credentials.empty() && IsElevated();
}

void PrivilegeEscalationAgentModule::Deauthenticate() {}

Core::CanvasMenuActionResult PrivilegeEscalationAgentModule::OnMenuAction(const Core::CanvasMenuActionRequest& request) {
    Core::CanvasMenuActionResult result;
    const bool elevationMenu = request.MenuId == "escalation_menu" ||
        request.MenuId == "privilegeescalationagent::escalation_menu";
    if (!elevationMenu || request.ActionId != "privilege.action.check") {
        result.Success = false;
        result.ErrorMessage = "Unknown privilege action.";
        return result;
    }

    if (IsElevated()) {
        result.NavigateToMenuId = "menu.back";
        return result;
    }

    result.Success = false;
    result.ErrorMessage = "Administrative rights must come from the operating system. Open an administrator terminal to run the operation.";
    return result;
}
