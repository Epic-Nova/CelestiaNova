#pragma once

#include "Core/ModuleAPI.h"
#include "Core/IExtensionInterface.h"
#include "ExtensionSpecific/IExtensionCliProvider.h"
#include "ExtensionSpecific/INovaCapabilityProvider.h"

#include <mutex>

#ifdef MariaDBOrchestrator_EXPORTS
#  define MARIADBORCHESTRATOR_API NOVA_EXPORT
#else
#  define MARIADBORCHESTRATOR_API NOVA_IMPORT
#endif

class MARIADBORCHESTRATOR_API MariaDBOrchestratorModule : public IExtensionInterface,
                                                       public Core::IExtensionCliProvider,
                                                       public Core::INovaCapabilityProvider {
public:
    MariaDBOrchestratorModule();
    ~MariaDBOrchestratorModule() override;

    void StartupModule() override;
    void ShutdownModule() override;
    std::vector<Core::FExtensionCliArgDescriptor> GetCliArgDescriptors() const override;
    void ApplyCliArgs(const std::vector<Core::FExtensionCliArg>& args) override;
    Core::NovaCapabilityDescriptor GetCapabilityDescriptor() const override;
    Core::NovaHealthSnapshot GetHealthSnapshot() const override;

private:
    void SaveHealth(const char* status, const char* summary);
    mutable std::mutex healthMutex_;
    Core::NovaHealthSnapshot health_;
};

#ifdef MariaDBOrchestrator_EXPORTS
NOVA_DECLARE_MODULE_FACTORY(MARIADBORCHESTRATOR_API, MariaDBOrchestratorModule)
#endif

