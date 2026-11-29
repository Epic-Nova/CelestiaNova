#pragma once

#include <atomic>

#include "Core/IExtensionInterface.h"
#include "Core/ModuleAPI.h"
#include "ExtensionSpecific/INovaCapabilityProvider.h"

class EtherCoreModule : public IExtensionInterface, public Core::INovaCapabilityProvider {
public:
    void StartupModule() override;
    void ShutdownModule() override;

    Core::NovaCapabilityDescriptor GetCapabilityDescriptor() const override;
    Core::NovaHealthSnapshot GetHealthSnapshot() const override;

private:
    std::atomic_bool running_{false};
};
