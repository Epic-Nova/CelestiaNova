#pragma once

#include "Core/ModuleAPI.h"
#include "ExtensionSpecific/IInfrastructurePlanner.h"
#include "Core/IExtensionInterface.h"
#include "ExtensionSpecific/INovaCapabilityProvider.h"
#include "ExtensionSpecific/IExtensionCliProvider.h"
#include "ExtensionSpecific/IOrchestrationSurfaces.h"

#ifdef CoreOrchestrator_EXPORTS
#  define COREORCHESTRATOR_API NOVA_EXPORT
#else
#  define COREORCHESTRATOR_API NOVA_IMPORT
#endif

class COREORCHESTRATOR_API CoreOrchestratorModule :
    public IExtensionInterface,
    public Core::INovaCapabilityProvider,
    public Core::IExtensionCliProvider,
    public Core::IOrchestratorSetupProfileProvider,
    public Core::IInfrastructurePlanner,
    public Core::IOrchestratorInteractionLifecycleProvider,
    public Core::IOwnerServerSetup {
public:
    CoreOrchestratorModule();
    ~CoreOrchestratorModule() override;
    Core::OwnerSetupResult RunOwnerAction(Core::OwnerAction action, const std::string& workspace, const std::string& planFile) override;

    std::string PreviewInfrastructurePlan(const std::string& workspace, const std::string& planFile,
                                           const std::string& catalog) override;
    std::string CreateInfrastructurePlan(const std::string& workspace, const std::string& planFile,
                                          const std::string& catalog, const std::string& offerings) override;
    void StartupModule() override;
    void ShutdownModule() override;

    Core::NovaCapabilityDescriptor GetCapabilityDescriptor() const override;
    Core::NovaHealthSnapshot GetHealthSnapshot() const override;
    std::vector<Core::FExtensionCliArgDescriptor> GetCliArgDescriptors() const override;
    void ApplyCliArgs(const std::vector<Core::FExtensionCliArg>& args) override;

    std::vector<Core::SetupProfileDepth> GetSupportedProfileDepths() const override;
    Core::OrchestratorSetupSurface BuildSetupSurface(const Core::SetupSurfaceRequest& request,
                                                     Core::SetupProfileDepth depth) const override;
    Core::InteractionLifecycleContract GetInteractionLifecycleContract() const override;
};
