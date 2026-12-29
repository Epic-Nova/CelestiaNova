#include "PrivateService.h"

class NovaFleetRegistryServiceModule final : public NovaPrivate::Service {
public:
    NovaFleetRegistryServiceModule() : Service("novafleetregistryservice", "fleet", "CELESTIA_FLEET_REGISTRY_CONFIG") {}
};

NOVA_DECLARE_MODULE_FACTORY(NOVA_EXPORT, NovaFleetRegistryServiceModule)
