#pragma once

#include "Core/ModuleAPI.h"
#include "Core/IExtensionInterface.h"
#include "ExtensionSpecific/IExtensionCliProvider.h"
#include "ExtensionSpecific/INovaCapabilityProvider.h"
#include <memory>

namespace NovaCDN { class CdnRuntime; }

#ifdef NovaCDNService_EXPORTS
#  define NOVACDNSERVICE_API NOVA_EXPORT
#else
#  define NOVACDNSERVICE_API NOVA_IMPORT
#endif

class NOVACDNSERVICE_API NovaCDNServiceModule : public IExtensionInterface,
                                               public Core::IExtensionCliProvider,
                                               public Core::INovaCapabilityProvider {
public:
    NovaCDNServiceModule();
    ~NovaCDNServiceModule() override;

    void StartupModule() override;
    void ShutdownModule() override;
    std::vector<Core::FExtensionCliArgDescriptor> GetCliArgDescriptors() const override;
    void ApplyCliArgs(const std::vector<Core::FExtensionCliArg>& args) override;
    Core::NovaCapabilityDescriptor GetCapabilityDescriptor() const override;
    Core::NovaHealthSnapshot GetHealthSnapshot() const override;

private:
    std::unique_ptr<NovaCDN::CdnRuntime> Runtime_;
};

#ifdef NovaCDNService_EXPORTS
NOVA_DECLARE_MODULE_FACTORY(NOVACDNSERVICE_API, NovaCDNServiceModule)
#endif

