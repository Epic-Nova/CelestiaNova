#include <httplib.h>

#if defined(__APPLE__) && !defined(CPPHTTPLIB_USE_CERTS_FROM_MACOSX_KEYCHAIN)
#error The native client requires macOS Keychain trust support.
#endif

// Keep the real inline implementation reachable even in Release builds.
// Linking must resolve its OpenSSL, Security and CoreFoundation references.
int main() {
    auto* context = SSL_CTX_new(TLS_client_method());
    if (!context) return 1;
    const bool loaded = httplib::tls::load_system_certs(context);
    SSL_CTX_free(context);
    return loaded ? 0 : 1;
}
