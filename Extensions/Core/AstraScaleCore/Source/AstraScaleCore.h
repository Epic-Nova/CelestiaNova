#pragma once

#include "Core/ModuleAPI.h"
#include "Core/IExtensionInterface.h"
#include "ExtensionSpecific/ICanvasLiveFieldProvider.h"
#include "ExtensionSpecific/IMenuActionProvider.h"
#include "ExtensionSpecific/INovaCapabilityProvider.h"
#include "ExtensionSpecific/IExtensionCliProvider.h"
#include "ExtensionSpecific/IPersistenceSurfaces.h"
#include "ExtensionSpecific/IOrchestrationSurfaces.h"

#include <mutex>

#ifdef AstraScaleCore_EXPORTS
#  define ASTRASCALECORE_API NOVA_EXPORT
#else
#  define ASTRASCALECORE_API NOVA_IMPORT
#endif

class ASTRASCALECORE_API AstraScaleCoreModule :
    public IExtensionInterface,
    public Core::INovaCapabilityProvider,
    public Core::ICanvasLiveFieldProvider,
    public Core::IMenuActionProvider,
    public Core::IExtensionCliProvider,
    public Core::IOrchestratorSetupProfileProvider,
    public Core::IOrchestratorInteractionLifecycleProvider,
    public Core::INovaPersistenceSurface,
    public Core::INovaPersistenceSurfaceProvider {
public:
    AstraScaleCoreModule();
    ~AstraScaleCoreModule() override;

    void StartupModule() override;
    void ShutdownModule() override;

    Core::NovaCapabilityDescriptor GetCapabilityDescriptor() const override;
    Core::NovaHealthSnapshot GetHealthSnapshot() const override;
    bool ReadCanvasLiveField(const std::string& key, std::string& value) const override;
    Core::CanvasMenuActionResult OnMenuAction(const Core::CanvasMenuActionRequest& request) override;
    std::vector<Core::FExtensionCliArgDescriptor> GetCliArgDescriptors() const override;
    void ApplyCliArgs(const std::vector<Core::FExtensionCliArg>& args) override;

    std::vector<Core::SetupProfileDepth> GetSupportedProfileDepths() const override;
    Core::OrchestratorSetupSurface BuildSetupSurface(const Core::SetupSurfaceRequest& request,
                                                     Core::SetupProfileDepth depth) const override;
    Core::InteractionLifecycleContract GetInteractionLifecycleContract() const override;

    std::string GetPersistenceSurfaceId() const override;
    bool ReadRecord(const Core::PersistenceReadRequest& request, Core::PersistenceRecord& outRecord) const override;
    bool WriteRecord(const Core::PersistenceWriteRequest& request) const override;
    std::vector<Core::PersistenceRecord> ListRecords(const Core::PersistenceListRequest& request) const override;
    std::vector<Core::PersistenceBinding> GetPersistenceBindings() const override;

private:
    Core::NovaHealthSnapshot RefreshInstalledProfile();
    void SavePreviewHealth(const char* status, const std::string& summary);
    mutable std::mutex healthMutex_;
    Core::NovaHealthSnapshot profileHealth_{"unknown", "The installed Shard profile has not been checked.", {}};
    Core::NovaHealthSnapshot previewHealth_{"unknown", "No local scaling preview has been evaluated.", {}};
};
