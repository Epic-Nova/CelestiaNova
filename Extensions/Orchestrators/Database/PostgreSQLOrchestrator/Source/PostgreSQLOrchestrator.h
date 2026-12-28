#pragma once

#include "Core/ModuleAPI.h"
#include "Core/IExtensionInterface.h"
#include "ExtensionSpecific/IExtensionCliProvider.h"
#include "ExtensionSpecific/INovaCapabilityProvider.h"
#include "PostgreSQLProvider.h"

class PostgreSQLOrchestratorModule : public IExtensionInterface,
                                     public Core::IExtensionCliProvider,
                                     public Core::INovaCapabilityProvider,
                                     public PostgreSQL::IPostgreSQLProvider {
public:
    void StartupModule() override {}
    void ShutdownModule() override {}
    std::vector<Core::FExtensionCliArgDescriptor> GetCliArgDescriptors() const override;
    void ApplyCliArgs(const std::vector<Core::FExtensionCliArg>& args) override;
    Core::NovaCapabilityDescriptor GetCapabilityDescriptor() const override;
    Core::NovaHealthSnapshot GetHealthSnapshot() const override;
    PostgreSQL::Instance PreparePostgreSQL(const std::string& name, bool start) override;
    void StopPostgreSQL(const std::string& name) override;
};
