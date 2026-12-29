#include "../../NovaFleetRegistryService/Source/PrivateService.h"

class NovaPackageServiceModule final : public NovaPrivate::Service {
public:
    NovaPackageServiceModule() : Service("novapackageservice", "package", "CELESTIA_PACKAGE_CONFIG") {}
};

NOVA_DECLARE_MODULE_FACTORY(NOVA_EXPORT, NovaPackageServiceModule)
