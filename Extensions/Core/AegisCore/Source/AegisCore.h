#pragma once

#include "Core/ModuleAPI.h"
#include "Core/IExtensionInterface.h"
#include "ExtensionSpecific/IMenuActionProvider.h"
#include "ExtensionSpecific/IAegisOperatorSession.h"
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
                                      public Core::ICanvasMenuBodyProvider {
public:
    AegisCoreModule();
    ~AegisCoreModule() override;

    void StartupModule() override;
    void ShutdownModule() override;
    Core::CanvasMenuActionResult OnMenuAction(const Core::CanvasMenuActionRequest& request) override;
    bool HasAuthenticatedAegisSession() const override;
    std::uint64_t OperatorSessionGeneration() const override;
    bool AuthorizeOperatorRequest(const std::string& origin, Core::SecureHttpsRequest& request,
                                  std::uint64_t& generation) const override;
    ftxui::Component BuildCanvasMenuBody(const std::string& menuId) override;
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
        bool localTest = false;
        std::string verificationUri;
        AegisLogin::Phase phase = AegisLogin::Phase::SignedOut;
        std::string message;
        std::optional<AegisLogin::DeviceTiming> timing;
        std::string accessToken;
        std::chrono::steady_clock::time_point expiry{};
    };

    void StartLogin();
    void RestoreSavedOperatorSession();
    void AdvanceLogin();
    void ResetLogin(AegisLogin::Phase phase);
    void FailLogin(std::string message);
    void OpenApprovalBrowser();
    void CancelPendingLogin();
    ftxui::Component BuildLoginView();
    bool ApproveLocalBypass(const Core::CanvasMenuActionRequest& request, std::string& outError);
    void Logout(bool revoke = false);
    mutable std::mutex SessionMutex_;
    SessionState Session_;
    std::uint64_t SessionGeneration_ = 0;
    bool CheckedSavedSession_ = false;
    std::future<Core::SecureHttpsResponse> LoginOperation_;
};

#ifdef AegisCore_EXPORTS
NOVA_DECLARE_MODULE_FACTORY(AEGISCORE_API, AegisCoreModule)
#endif

