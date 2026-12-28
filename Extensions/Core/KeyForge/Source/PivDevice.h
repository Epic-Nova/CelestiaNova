#pragma once
#ifdef NOVA_YKPIV
#include <openssl/evp.h>
#include <memory>
#include <string>
#include <cstdint>

namespace KeyForge {
// A short-lived PC/SC connection to a single serial and slot. The adapter
// holds no private keys between commands.
class PivDevice {
    struct Impl;
    std::unique_ptr<Impl> impl_;
public:
    using Key = std::unique_ptr<EVP_PKEY, decltype(&EVP_PKEY_free)>;
    PivDevice(std::uint32_t serial, unsigned char slot);
    ~PivDevice();
    Key ReadPublic();
    std::string Certificate();
    void Authorize();
    void Create(EVP_PKEY* import);
    std::string Sign(const std::string& data);
    void Install(std::string der);
};
}
#endif
