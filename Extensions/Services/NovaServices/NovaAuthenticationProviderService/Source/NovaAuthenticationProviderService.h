#pragma once

#include "Core/ModuleAPI.h"
#include "Core/IExtensionInterface.h"
#include "ExtensionSpecific/INovaCapabilityProvider.h"
#include "ExtensionSpecific/IAuthenticationHealthProvider.h"
#include <memory>

#ifdef NovaAuthenticationProviderService_EXPORTS
#  define NOVAAUTHENTICATIONPROVIDERSERVICE_API NOVA_EXPORT
#else
#  define NOVAAUTHENTICATIONPROVIDERSERVICE_API NOVA_IMPORT
#endif

namespace AuthenticationHealth { class Monitor; }
namespace AuthenticationProviders { class Placement; }

class NOVAAUTHENTICATIONPROVIDERSERVICE_API NovaAuthenticationProviderServiceModule : public IExtensionInterface,
    public Core::INovaCapabilityProvider, public Core::IAuthenticationHealthProvider {
public:
    NovaAuthenticationProviderServiceModule();
    ~NovaAuthenticationProviderServiceModule() override;
    void StartupModule() override;
    void ShutdownModule() override;
    Core::NovaCapabilityDescriptor GetCapabilityDescriptor() const override;
    Core::NovaHealthSnapshot GetHealthSnapshot() const override;
    std::string BuildAuthenticationHealthJson() const override;
private:
    std::unique_ptr<AuthenticationHealth::Monitor> Monitor_;
    std::unique_ptr<AuthenticationProviders::Placement> Placement_;
};

#ifdef NovaAuthenticationProviderService_EXPORTS
NOVA_DECLARE_MODULE_FACTORY(NOVAAUTHENTICATIONPROVIDERSERVICE_API, NovaAuthenticationProviderServiceModule)
#endif
