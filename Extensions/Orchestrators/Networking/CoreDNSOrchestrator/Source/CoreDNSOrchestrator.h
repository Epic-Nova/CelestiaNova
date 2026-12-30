#pragma once

#include "Core/ModuleAPI.h"
#include "Core/IExtensionInterface.h"
#include "ExtensionSpecific/IExtensionCliProvider.h"
#include "ExtensionSpecific/INovaCapabilityProvider.h"
#include "LocalManagementEditor.h"

#ifdef CoreDNSOrchestrator_EXPORTS
#  define COREDNSORCHESTRATOR_API NOVA_EXPORT
#else
#  define COREDNSORCHESTRATOR_API NOVA_IMPORT
#endif

class COREDNSORCHESTRATOR_API CoreDNSOrchestratorModule : public IExtensionInterface,
#ifndef _WIN32
                                                       public CanvasCore::ILocalManagementEditor,
#endif
                                                       public Core::IExtensionCliProvider,
                                                       public Core::INovaCapabilityProvider {
public:
    CoreDNSOrchestratorModule();
    ~CoreDNSOrchestratorModule() override;

    void StartupModule() override;
    void ShutdownModule() override;
    std::vector<Core::FExtensionCliArgDescriptor> GetCliArgDescriptors() const override;
    void ApplyCliArgs(const std::vector<Core::FExtensionCliArg>& args) override;
#ifndef _WIN32
    CanvasCore::LocalEditResult EditLocal(const std::string&, const CanvasCore::LocalAccess&) override;
#endif

    Core::NovaCapabilityDescriptor GetCapabilityDescriptor() const override;
    Core::NovaHealthSnapshot GetHealthSnapshot() const override;
};
