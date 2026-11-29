#pragma once

#include "Core/ModuleAPI.h"
#include "Core/IExtensionInterface.h"
#include "ExtensionSpecific/IExtensionCliProvider.h"
#include "ExtensionSpecific/INovaCapabilityProvider.h"

#include <mutex>

#ifdef RedisOrchestrator_EXPORTS
#  define REDISORCHESTRATOR_API NOVA_EXPORT
#else
#  define REDISORCHESTRATOR_API NOVA_IMPORT
#endif

class REDISORCHESTRATOR_API RedisOrchestratorModule : public IExtensionInterface,
                                                     public Core::IExtensionCliProvider,
                                                     public Core::INovaCapabilityProvider {
public:
    RedisOrchestratorModule();
    ~RedisOrchestratorModule() override;

    void StartupModule() override;
    void ShutdownModule() override;
    std::vector<Core::FExtensionCliArgDescriptor> GetCliArgDescriptors() const override;
    void ApplyCliArgs(const std::vector<Core::FExtensionCliArg>& args) override;

    Core::NovaCapabilityDescriptor GetCapabilityDescriptor() const override;
    Core::NovaHealthSnapshot GetHealthSnapshot() const override;

private:
#ifndef _WIN32
    void SaveHealth(const char* status, const char* summary);
#endif
    mutable std::mutex healthMutex_;
    Core::NovaHealthSnapshot health_;
};
