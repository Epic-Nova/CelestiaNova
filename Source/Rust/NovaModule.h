#pragma once
#include "NovaExtension.h"
#include <fstream>

namespace {
struct Manifest {
    static constexpr auto id=NOVA_RUST_MODULE;
#ifdef NOVA_RUST_CERTIFICATES
    static constexpr auto host=NOVA_RUST_TLS_HOST;
    static constexpr auto scope=NOVA_RUST_TLS_SCOPE;
#endif
    static Core::NovaCapabilityDescriptor Describe() {
        Core::NovaCapabilityDescriptor result;
        result.providerId=id;
        auto& registry=Core::ExtensionRegistry::Instance();
        if (const auto* module=registry.GetExtensionDescriptor(id)) {
            result.displayName=module->name;
            result.description=module->description;
        }
        try {
            std::ifstream input(registry.GetExtensionDescriptorPath(id));
            if (!input) return result;
            const auto doc=nlohmann::json::parse(input);
            const auto& contract=doc.at("optional").at("rustService");
            result.serviceCapabilities=contract.value("capabilities",std::vector<std::string>{});
            result.healthEndpoints=contract.value("healthEndpoints",std::vector<std::string>{});
        } catch (...) { /* discovery metadata is optional */ }
        return result;
    }
};
using RustModule=NovaRust::Module<Manifest>;
}
NOVA_DECLARE_MODULE_FACTORY(NOVA_EXPORT, RustModule)
