#pragma once

#include "Core/ModuleAPI.h"
#include "Core/IExtensionInterface.h"
#include "ExtensionSpecific/IExtensionCliProvider.h"
#include "ExtensionSpecific/INovaCapabilityProvider.h"
#include "LocalManagementEditor.h"

class StalwartOrchestratorModule : public IExtensionInterface,
#ifdef __linux__
                                   public CanvasCore::ILocalManagementEditor,
#endif
                                   public Core::IExtensionCliProvider,
                                   public Core::INovaCapabilityProvider {
public:
    void StartupModule() override {}
    void ShutdownModule() override {}
    std::vector<Core::FExtensionCliArgDescriptor> GetCliArgDescriptors() const override;
    void ApplyCliArgs(const std::vector<Core::FExtensionCliArg>& args) override;
#ifdef __linux__
    std::vector<std::string> LocalEditTargets() const override;
    CanvasCore::LocalEditResult EditLocal(const std::string&, const CanvasCore::LocalAccess&) override;
#endif
    Core::NovaCapabilityDescriptor GetCapabilityDescriptor() const override;
    Core::NovaHealthSnapshot GetHealthSnapshot() const override;
};
