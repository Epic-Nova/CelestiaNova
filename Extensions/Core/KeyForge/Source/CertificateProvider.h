#pragma once

#include <string>

namespace KeyForge {

// Materialized paths are for the TLS terminator only. Never return private key bytes.
struct CertificateFiles {
    std::string chain;
    std::string key;
};

class ICertificateProvider {
public:
    virtual ~ICertificateProvider() = default;
    virtual CertificateFiles EnsureCertificate(const std::string& scope, const std::string& hostname) = 0;
};

} // namespace KeyForge
