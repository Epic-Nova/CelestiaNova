#pragma once

#include <optional>
#include <string>

#if defined(__APPLE__)
#include <Security/Security.h>
#elif defined(__linux__)
#include <cstdlib>
#include <dlfcn.h>
#endif

// Only Aegis' short-lived interactive credential belongs in the desktop vault.
// Workload and PKI material always use their own KeyForge stores.
namespace KeyForge::DesktopSession {

#if defined(__APPLE__)
inline CFMutableDictionaryRef Query() {
    auto query = CFDictionaryCreateMutable(nullptr, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(query, kSecClass, kSecClassGenericPassword);
    CFDictionarySetValue(query, kSecAttrService, CFSTR("net.epicnova.celestia"));
    CFDictionarySetValue(query, kSecAttrAccount, CFSTR("aegis-native-operator"));
    CFDictionarySetValue(query, kSecAttrSynchronizable, kCFBooleanFalse);
    return query;
}

inline bool Save(const std::string& value) {
    auto query = Query();
    auto data = CFDataCreate(nullptr, reinterpret_cast<const UInt8*>(value.data()), value.size());
    auto update = CFDictionaryCreateMutable(nullptr, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(update, kSecValueData, data);
    auto status = SecItemUpdate(query, update);
    if (status == errSecItemNotFound) {
        CFDictionarySetValue(query, kSecValueData, data);
        status = SecItemAdd(query, nullptr);
    }
    CFRelease(update);
    CFRelease(data);
    CFRelease(query);
    return status == errSecSuccess;
}

inline std::optional<std::string> Read() {
    auto query = Query();
    CFDictionarySetValue(query, kSecReturnData, kCFBooleanTrue);
    CFTypeRef result = nullptr;
    auto status = SecItemCopyMatching(query, &result);
    CFRelease(query);
    if (status != errSecSuccess || !result) return {};
    std::optional<std::string> value;
    auto data = static_cast<CFDataRef>(result);
    if (CFGetTypeID(result) == CFDataGetTypeID() && CFDataGetLength(data) > 0 && CFDataGetLength(data) <= 16384) {
        value.emplace(reinterpret_cast<const char*>(CFDataGetBytePtr(data)), CFDataGetLength(data));
    }
    CFRelease(result);
    return value;
}

inline void Clear() {
    auto query = Query();
    SecItemDelete(query);
    CFRelease(query);
}

#elif defined(__linux__)
// Load the optional desktop Secret Service client only in a user session.
// The server image has no dependency on GLib. Use only libsecret-1's public
// opaque schema and synchronous password API and keep its GTypes loaded.
class SecretService {
    struct Schema;
    struct Cancellable;
    struct Error;
    using NewSchema = Schema* (*)(const char*, int, ...);
    using Store = int (*)(const Schema*, const char*, const char*, const char*, Cancellable*, Error**, ...);
    using Lookup = char* (*)(const Schema*, Cancellable*, Error**, ...);
    using Remove = int (*)(const Schema*, Cancellable*, Error**, ...);
    using Release = void (*)(char*);

    Schema* schema_ = nullptr;
    Store store_ = nullptr;
    Lookup lookup_ = nullptr;
    Remove remove_ = nullptr;
    Release free_ = nullptr;
    const char* const end_ = nullptr;

public:
    SecretService() {
        if (!std::getenv("DBUS_SESSION_BUS_ADDRESS") && !std::getenv("XDG_RUNTIME_DIR")) return;
        auto* library = dlopen("libsecret-1.so.0", RTLD_LOCAL | RTLD_NOW);
        if (!library) return;
        const auto make = reinterpret_cast<NewSchema>(dlsym(library, "secret_schema_new"));
        store_ = reinterpret_cast<Store>(dlsym(library, "secret_password_store_sync"));
        lookup_ = reinterpret_cast<Lookup>(dlsym(library, "secret_password_lookup_sync"));
        remove_ = reinterpret_cast<Remove>(dlsym(library, "secret_password_clear_sync"));
        free_ = reinterpret_cast<Release>(dlsym(library, "secret_password_free"));
        if (make && store_ && lookup_ && remove_ && free_) {
            constexpr int noFlags = 0, stringAttribute = 0;
            schema_ = make("net.epicnova.celestia.Operator", noFlags, "account", stringAttribute, end_);
        }
    }

    bool Save(const std::string& value) const {
        return schema_ && store_(schema_, nullptr, "Celestia Nova network login", value.c_str(), nullptr, nullptr,
                                 "account", "aegis-native-operator", end_);
    }
    std::optional<std::string> Read() const {
        if (!schema_) return {};
        auto* data = lookup_(schema_, nullptr, nullptr, "account", "aegis-native-operator", end_);
        if (!data) return {};
        std::string value(data);
        free_(data);
        return value;
    }
    void Clear() const {
        if (schema_) remove_(schema_, nullptr, nullptr, "account", "aegis-native-operator", end_);
    }
};

inline const SecretService& Service() {
    static const SecretService instance;
    return instance;
}

inline bool Save(const std::string& value) { return Service().Save(value); }
inline std::optional<std::string> Read() { return Service().Read(); }
inline void Clear() { Service().Clear(); }
#else
inline bool Save(const std::string&) { return false; }
inline std::optional<std::string> Read() { return {}; }
inline void Clear() {}
#endif
} // namespace KeyForge::DesktopSession
