#pragma once

#include "Core/ModuleAPI.h"
#include "Core/IExtensionInterface.h"
#include "ExtensionSpecific/IExtensionCliProvider.h"
#include "ExtensionSpecific/INovaCapabilityProvider.h"
#include "ExtensionSpecific/IPkceChallengeProvider.h"
#include "ExtensionSpecific/IOperatorCredentialVault.h"
#include "KeyForgeDeploymentContracts.h"
#include "CertificateProvider.h"
#include "AttachmentClient.h"
#include "OAuthAccessTokenCache.h"

#include <map>
#include <mutex>
#include <optional>
#include <memory>

namespace KeyForge { class WorkloadService; }

#ifdef KeyForge_EXPORTS
#  define KEYFORGE_API NOVA_EXPORT
#else
#  define KEYFORGE_API NOVA_IMPORT
#endif

class KEYFORGE_API KeyForgeModule : public IExtensionInterface,
                                   public Core::IExtensionCliProvider,
                                   public KeyForge::IDeploymentSecretBroker,
                                   public KeyForge::ICertificateProvider,
                                   public KeyForge::IAttachmentClient,
                                   public Core::INovaCapabilityProvider,
                                   public Core::IPkceChallengeProvider,
                                   public Core::IOperatorCredentialVault {
public:
    KeyForgeModule();
    ~KeyForgeModule() override;

    void StartupModule() override;
    void ShutdownModule() override;
    std::vector<Core::FExtensionCliArgDescriptor> GetCliArgDescriptors() const override;
    void ApplyCliArgs(const std::vector<Core::FExtensionCliArg>& args) override;

    Core::NovaCapabilityDescriptor GetCapabilityDescriptor() const override;
    Core::NovaHealthSnapshot GetHealthSnapshot() const override;
    std::optional<Core::PkceChallenge> GeneratePkceChallenge() const override;
    bool SaveOperatorSession(const std::string& session) override;
    std::optional<std::string> ReadOperatorSession() const override;
    void ClearOperatorSession() override;


    std::string DnsAttachment(const std::string& action, const std::string& type,
                              const std::string& body) const override;
    KeyForge::CertificateFiles EnsureCertificate(const std::string& scope, const std::string& hostname) override;
    KeyForge::OAuthApplicationLease EnsureOAuthApplication(
        const KeyForge::OAuthApplicationRequest& request) override;
    KeyForge::DeviceAuthorizationResponse BeginDeviceAuthorization(
        const KeyForge::DeviceAuthorizationRequest& request) override;
    KeyForge::DeviceTokenResponse PollDeviceAuthorization(
        const KeyForge::DeviceTokenRequest& request) override;
    KeyForge::RuntimeEnvironmentReceipt MaterializeRemoteRuntimeEnvironment(
        const KeyForge::RuntimeEnvironmentRequest& request) override;
    bool DispatchOAuthAuthenticatedRequest(const KeyForge::OAuthAuthenticatedRequest& request,
        std::function<void(KeyForge::OAuthAuthenticatedResponse)> onComplete) override;

private:
    bool StoreSecret(const std::string& reference, const std::string& value);
    std::optional<std::string> ReadSecret(const std::string& reference) const;
    std::string VaultPath() const;
    std::mutex OAuthLeaseMutex_;
    std::map<std::string, KeyForge::OAuthApplicationLease> OAuthLeases_;
    std::shared_ptr<KeyForge::OAuthAccessTokenCache> OAuthTokens_;
    std::shared_ptr<KeyForge::WorkloadService> WorkloadService_;
};
