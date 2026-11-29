#include "NovaStorageService.h"
#include "Core/NovaLog.h"

#if defined(__linux__)
#include "StorageListener.h"

#include <charconv>
#include <chrono>
#include <cstdlib>
#include <ctime>
#include <stdexcept>

namespace {

std::string Environment(const char* name, const char* fallback = "") {
    const auto* value = std::getenv(name);
    return value && *value ? value : fallback;
}

std::string UtcNow() {
    const auto time = std::chrono::system_clock::to_time_t(std::chrono::system_clock::now());
    std::tm utc {};
    gmtime_r(&time, &utc);
    char text[32] {};
    std::strftime(text, sizeof(text), "%Y-%m-%dT%H:%M:%SZ", &utc);
    return text;
}

NovaStorage::ListenerOptions LoadSettings() {
    NovaStorage::ListenerOptions options;
    options.stateDirectory = Environment("STORAGE_STATE_DIRECTORY");
    options.authorityCredential = Environment("STORAGE_AUTHORITY_TOKEN_FILE");
    options.catalogCredential = Environment("STORAGE_CATALOG_TOKEN_FILE");
    options.authorityOrigin = Environment("STORAGE_AUTHORITY_ORIGIN");
    options.itemDefinitions = Environment("STORAGE_ITEM_DEFINITIONS_FILE");
    options.cdnOrigin = Environment("STORAGE_CDN_ORIGIN");
    options.cdnEnvironment = Environment("STORAGE_CDN_ENVIRONMENT");
    options.cdnDeployment = Environment("STORAGE_CDN_DEPLOYMENT");
    options.bindAddress = Environment("STORAGE_BIND_ADDRESS", "127.0.0.1");
    options.allowPrivateBind = Environment("STORAGE_ALLOW_PRIVATE_BIND") == "true";
    options.allowInternalHttp = Environment("STORAGE_ALLOW_INTERNAL_HTTP") == "true";
    options.certificate = Environment("STORAGE_TLS_CERT_FILE");
    options.privateKey = Environment("STORAGE_TLS_KEY_FILE");
    const auto port = Environment("STORAGE_PORT", "8075");
    const auto result = std::from_chars(port.data(), port.data() + port.size(), options.port);
    if (result.ec != std::errc{} || result.ptr != port.data() + port.size()) {
        throw std::runtime_error("Storage port is invalid.");
    }
    return options;
}

} // namespace
#endif

#ifdef NovaStorageService_EXPORTS
NOVA_DECLARE_MODULE_FACTORY(NOVASTORAGESERVICE_API, NovaStorageServiceModule)
#endif

NovaStorageServiceModule::NovaStorageServiceModule() = default;
NovaStorageServiceModule::~NovaStorageServiceModule() { ShutdownModule(); }

void NovaStorageServiceModule::StartupModule() {
    std::lock_guard<std::mutex> lock(mutex_);
#if defined(__linux__)
    if (listener_) return;
    if (Environment("CELESTIA_STORAGE_API_ENABLED") != "1") {
        health_ = {"unknown", "The private Storage API is disabled.", UtcNow()};
        return;
    }
    try {
        listener_ = std::make_unique<NovaStorage::Listener>(LoadSettings());
        health_ = {"healthy", "Private Storage API is listening.", UtcNow()};
    } catch (...) {
        health_ = {"unhealthy", "Storage state, authority configuration, or listener is unavailable.", UtcNow()};
        NOVA_LOG("[NovaStorageService] Storage startup failed.", LogType::Error);
    }
#else
    health_ = {"unknown", "The private Storage API is supported on Linux.", {}};
#endif
}

void NovaStorageServiceModule::ShutdownModule() {
    std::lock_guard<std::mutex> lock(mutex_);
#if defined(__linux__)
    if (!listener_) return;
    listener_.reset();
    health_ = {"unknown", "The private Storage API is stopped.", UtcNow()};
#endif
}

Core::NovaCapabilityDescriptor NovaStorageServiceModule::GetCapabilityDescriptor() const {
    Core::NovaCapabilityDescriptor descriptor;
    descriptor.providerId = "novastorageservice";
    descriptor.displayName = "NovaStorageService";
    descriptor.description = "Private, revisioned per-account application storage and SPDS grant receipts.";
    descriptor.serviceCapabilities = {"storage.objects.read", "storage.objects.write", "storage.spds.grant"};
    return descriptor;
}

Core::NovaHealthSnapshot NovaStorageServiceModule::GetHealthSnapshot() const {
    std::lock_guard<std::mutex> lock(mutex_);
#if defined(__linux__)
    if (listener_ && !listener_->Ready()) {
        return {"unhealthy", "The private Storage listener is unavailable.", health_.updatedAtUtc};
    }
#endif
    return health_;
}
