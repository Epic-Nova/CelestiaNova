#pragma once

#include "Core/ModuleAPI.h"
#include "Core/IExtensionInterface.h"
#include "ExtensionSpecific/IMenuActionProvider.h"
#include "ExtensionSpecific/IAegisOperatorSession.h"
#include "ExtensionSpecific/INetworkClientSession.h"
#include "ExtensionSpecific/ICanvasMenuBodyProvider.h"
#include "ExtensionSpecific/IRemoteControl.h"
#include "DeviceApproval.h"
#include "NovaIdDeviceProtocol.h"
#include <chrono>
#include <future>
#include <mutex>
#include <string>

#ifdef AegisCore_EXPORTS
#  define AEGISCORE_API NOVA_EXPORT
#else
#  define AEGISCORE_API NOVA_IMPORT
#endif

class AEGISCORE_API AegisCoreModule : public IExtensionInterface,
                                      public Core::IMenuActionProvider,
                                      public Core::IAegisSessionCapabilityProvider,
                                      public Core::IAegisOperatorSession,
                                      public Core::INetworkClientSession,
                                      public Core::ICanvasMenuBodyProvider {
public:
    AegisCoreModule();
    ~AegisCoreModule() override;

    void StartupModule() override;
    void ShutdownModule() override;
    Core::CanvasMenuActionResult OnMenuAction(const Core::CanvasMenuActionRequest& request) override;
    bool HasAuthenticatedAegisSession() const override;
    bool SelectNetwork(const std::string& id, const std::string& gateway, bool remember) override;
    bool SetRememberLogin(bool enabled) override;
    bool RememberLoginEnabled() const override;
    bool IsNetworkAdmin() const override;
    std::string NetworkId() const override;
    std::string GatewayOrigin() const override;
    std::string NetworkStatus() const override;
    void DisconnectNetwork() override;
    std::uint64_t OperatorSessionGeneration() const override;
    bool AuthorizeOperatorRequest(const std::string& origin, Core::SecureHttpsRequest& request,
                                  std::uint64_t& generation) const override;
    bool RunCanvasMenuBody(const std::string& menuId, bool mouse, bool* quit = nullptr) override;
    bool AuthorizeRemoteControlDispatch(const std::string& targetId,
                                        const std::string& requiredCapability,
                                        Core::RemoteControlDispatchAuthorization& outAuthorization,
                                        std::string& outError) const override;

private:
    struct SessionState {
        std::string deviceCode;
        std::string userCode;
        std::optional<AegisLogin::Pkce> pkce;
        std::string gatewayOrigin;
        std::string portalOrigin;
        bool allowLoopbackApproval = false;
        std::string verificationUri;
        AegisLogin::Phase phase = AegisLogin::Phase::SignedOut;
        std::string message;
        std::optional<AegisLogin::DeviceTiming> timing;
        std::string accessToken;
        std::chrono::steady_clock::time_point expiry{};
    };

    void StartLogin();
    void RestoreSavedOperatorSession() const;
    bool SaveSessionLocked() const;
    bool AdminAccessLocked() const;
    void AdvanceLogin();
    void ResetLogin(AegisLogin::Phase phase);
    void FailLogin(std::string message);
    void OpenApprovalBrowser();
    void CancelPendingLogin();
    bool RunLogin(bool mouse);
    bool ApproveLocalBypass(const Core::CanvasMenuActionRequest& request, std::string& outError);
    void Logout(bool revoke = false);
    mutable std::mutex SessionMutex_;
    mutable SessionState Session_;
    mutable std::uint64_t SessionGeneration_ = 0;
    mutable bool CheckedSavedSession_ = false;
    mutable bool RememberLogin_ = false;
    mutable std::string SelectedId_, SelectedOrigin_;
    mutable std::string VaultStatus_;
    mutable std::chrono::steady_clock::time_point AdminUntil_{}, NextCheck_{}, CheckStarted_{};
    mutable std::future<Core::SecureHttpsResponse> AdminOperation_;
    std::future<Core::SecureHttpsResponse> LoginOperation_;
};

#ifdef AegisCore_EXPORTS
NOVA_DECLARE_MODULE_FACTORY(AEGISCORE_API, AegisCoreModule)
#endif

