#pragma once

#include "Core/ModuleAPI.h"
#include "Core/IExtensionInterface.h"
#include "Core/FTSTicker.h"
#include "ExtensionSpecific/ICanvasRuntimeSurfaceProvider.h"
#include "ExtensionSpecific/IMenuActionProvider.h"
#include "ExtensionSpecific/INovaCapabilityProvider.h"
#include "ExtensionSpecific/IInstanceConnectivityProvider.h"
#include "ExtensionSpecific/IExtensionCliProvider.h"
#include "ExtensionSpecific/ICanvasLiveFieldProvider.h"
#include "MeshCoreClientDelegate.h"
#include "ExtensionSpecific/IMeshOperator.h"

#include <map>
#include <memory>
#include <mutex>
#include <string>
#include <thread>

#ifdef MeshCore_EXPORTS
#  define MESHCORE_API NOVA_EXPORT
#else
#  define MESHCORE_API NOVA_IMPORT
#endif

namespace MeshCore {
class MeshClientDelegateImpl;
class MeshRegistrySync;
}

class MESHCORE_API MeshCoreModule : public IExtensionInterface,
                                    public Core::IMenuActionProvider,
                                    public Core::INovaCapabilityProvider,
                                    public Core::IInstanceConnectivityProvider,
                                    public Core::IExtensionCliProvider,
                                    public Core::IMeshOperator,
                                    public Core::ICanvasLiveFieldProvider {
public:
    MeshCoreModule();
    ~MeshCoreModule() override;

    void StartupModule() override;
    void ShutdownModule() override;

    Core::CanvasMenuActionResult OnMenuAction(const Core::CanvasMenuActionRequest& request) override;

    Core::NovaCapabilityDescriptor GetCapabilityDescriptor() const override;
    Core::NovaHealthSnapshot GetHealthSnapshot() const override;
    Core::NovaInstanceConnectivitySnapshot GetInstanceConnectivitySnapshot() const override;
    int GetInstanceConnectivityPriority() const override { return 100; }
    std::vector<Core::FExtensionCliArgDescriptor> GetCliArgDescriptors() const override;
    void ApplyCliArgs(const std::vector<Core::FExtensionCliArg>& args) override;
    bool ReadCanvasLiveField(const std::string& key, std::string& value) const override;

    std::future<Core::SecureHttpsResponse> ListMeshTargets(std::uint64_t session) override;
    std::future<Core::SecureHttpsResponse> ReviewMeshChange(std::uint64_t session, const Core::MeshChange&) override;
    std::future<Core::SecureHttpsResponse> ConfirmMeshChange(std::uint64_t session, const std::string& ticket) override;

private:
    struct LocalClientState;
    std::shared_ptr<LocalClientState> LocalClient_;
    std::thread LocalOperation_;
    std::mutex LocalOperationMutex_;
    bool StartLocalOperation(const std::string& operation, const std::string& target);
    void RefreshLocalConnection();
    struct LocalRegistryState;
    std::shared_ptr<LocalRegistryState> LocalRegistry_;
    void PublishLocalHeartbeat();
    mutable std::mutex RegistrySyncMutex_;
    bool RegistrySyncConfigured_ = false;
    std::unique_ptr<MeshCore::MeshRegistrySync> RegistrySync_;
    struct RegistryViewState;
    std::shared_ptr<RegistryViewState> RegistryView_;
    std::thread RegistryRead_;
    std::mutex RegistryReadMutex_;
    void RefreshRegistryView();
    std::string ReadRegistryView() const;
    void MoveRegistryViewPage(bool forward);
    MeshCore::FRemoteCommandReceipt SubmitRemoteCommand(const std::string& targetId, const std::string& commandId);
    void UpdateRemoteReceipt(const std::string& receiptId, const MeshCore::FRemoteCommandReceipt& receipt);
    void PublishToast(const std::string& title, const std::string& message, Core::CanvasNotificationSeverity severity) const;

    Core::FTSTicker::FDelegateHandle TickerHandle_;
    std::unique_ptr<MeshCore::MeshClientDelegateImpl> ClientDelegate_;
    mutable std::mutex ReceiptMutex_;
    std::map<std::string, MeshCore::FRemoteCommandReceipt> Receipts_;
};
