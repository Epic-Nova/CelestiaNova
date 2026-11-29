#pragma once

#include "Core/IExtensionInterface.h"
#include "Core/ModuleAPI.h"
#include "ExtensionSpecific/INovaCapabilityProvider.h"

#include <memory>
#include <mutex>

#if defined(__linux__)
namespace NovaStorage { class Listener; }
#endif

#ifdef NovaStorageService_EXPORTS
#  define NOVASTORAGESERVICE_API NOVA_EXPORT
#else
#  define NOVASTORAGESERVICE_API NOVA_IMPORT
#endif

class NOVASTORAGESERVICE_API NovaStorageServiceModule : public IExtensionInterface, public Core::INovaCapabilityProvider {
public:
    NovaStorageServiceModule();
    ~NovaStorageServiceModule() override;

    void StartupModule() override;
    void ShutdownModule() override;
    Core::NovaCapabilityDescriptor GetCapabilityDescriptor() const override;
    Core::NovaHealthSnapshot GetHealthSnapshot() const override;

private:
    mutable std::mutex mutex_;
    Core::NovaHealthSnapshot health_;
#if defined(__linux__)
    std::unique_ptr<NovaStorage::Listener> listener_;
#endif
};
