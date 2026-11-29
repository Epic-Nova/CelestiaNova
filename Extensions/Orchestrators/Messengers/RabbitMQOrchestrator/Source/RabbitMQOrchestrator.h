#pragma once

#include "Core/ModuleAPI.h"
#include "Core/IExtensionInterface.h"
#include "ExtensionSpecific/IExtensionCliProvider.h"
#include "ExtensionSpecific/INovaCapabilityProvider.h"

#include <mutex>

#ifdef RabbitMQOrchestrator_EXPORTS
#  define RABBITMQORCHESTRATOR_API NOVA_EXPORT
#else
#  define RABBITMQORCHESTRATOR_API NOVA_IMPORT
#endif

class RABBITMQORCHESTRATOR_API RabbitMQOrchestratorModule : public IExtensionInterface,
                                                           public Core::IExtensionCliProvider,
                                                           public Core::INovaCapabilityProvider {
public:
    RabbitMQOrchestratorModule();
    ~RabbitMQOrchestratorModule() override;

    void StartupModule() override;
    void ShutdownModule() override;
    std::vector<Core::FExtensionCliArgDescriptor> GetCliArgDescriptors() const override;
    void ApplyCliArgs(const std::vector<Core::FExtensionCliArg>& args) override;
    Core::NovaCapabilityDescriptor GetCapabilityDescriptor() const override;
    Core::NovaHealthSnapshot GetHealthSnapshot() const override;

private:
    void SaveHealth(const char* status, const char* summary);
    std::mutex operationMutex_;
    mutable std::mutex healthMutex_;
    Core::NovaHealthSnapshot health_;
};

#ifdef RabbitMQOrchestrator_EXPORTS
NOVA_DECLARE_MODULE_FACTORY(RABBITMQORCHESTRATOR_API, RabbitMQOrchestratorModule)
#endif

