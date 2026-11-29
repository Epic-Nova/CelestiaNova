#pragma once

#include <string>
#include "Core/ModuleAPI.h"

#include "ExtensionSpecific/IExtensionAgent.h"

namespace Core {

enum class EEscalationStatus {
    NotRequired,
    Pending,
    Authenticated,
    Denied
};

struct EscalationHandle {
    EEscalationStatus Status = EEscalationStatus::NotRequired;
    std::string Token; // Reserved for ABI compatibility. The OS status provider leaves this empty.
};

/**
 * Interface for extensions providing privilege escalation capabilities.
 */
class IPrivilegeEscalationAgent {
public:
    virtual ~IPrivilegeEscalationAgent() = default;

    /**
     * Checks whether the operating system has elevated the current process.
     */
    virtual bool IsElevated() const = 0;

    /**
     * Reports the current escalation status without returning credentials.
     */
    virtual EscalationHandle GetEscalationHandle() = 0;

    /**
     * Returns a noninteractive prefix for fixed platform package commands when available.
     */
    virtual std::string GetElevatedCommandPrefix() const = 0;

    /**
     * Returns the menu that explains the OS permission requirement.
     */
    virtual std::string GetEscalationMenuId() const = 0;

    /**
     * Legacy compatibility method. An empty input queries the process rights.
     * Credentials are rejected.
     */
    virtual bool Authenticate(const std::string& credentials) = 0;

    /**
     * Legacy compatibility method. The provider owns no authentication state.
     */
    virtual void Deauthenticate() = 0;
};

} // namespace Core
