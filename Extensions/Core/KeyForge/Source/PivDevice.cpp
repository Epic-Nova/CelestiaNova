#include "PivDevice.h"

#ifdef NOVA_YKPIV
#include "Utils/PrivateDirectory.h"
#include <ykpiv/ykpiv.h>
#include <openssl/core_names.h>
#include <openssl/crypto.h>
#include <openssl/params.h>
#include <dlfcn.h>
#include <array>
#include <stdexcept>

namespace KeyForge {
namespace {
void Require(bool ok, const char* message) {
    if (!ok) throw std::runtime_error(message);
}
template<typename T>
struct Wipe {
    T& value;
    ~Wipe() { OPENSSL_cleanse(value.data(), value.size()); }
};
struct Library {
    void* handle = dlopen("libykpiv.so.2", RTLD_LOCAL | RTLD_NOW);
    ~Library() { if (handle) dlclose(handle); }
    template<typename T> T Symbol(const char* name) const {
        Require(handle, "PIV requires libykpiv.so.2 and PC/SC.");
        auto fn = reinterpret_cast<T>(dlsym(handle, name));
        Require(fn, "Install a compatible libykpiv 2.7 or later.");
        return fn;
    }
};
}

struct PivDevice::Impl {
    Library driver;
    // Resolve the complete ABI before making any change to a slot.
#define PIV_FN(name) decltype(&ykpiv_##name) name = driver.Symbol<decltype(&ykpiv_##name)>("ykpiv_" #name)
    PIV_FN(init);
    PIV_FN(done);
    PIV_FN(connect);
    PIV_FN(get_serial);
    PIV_FN(get_metadata);
    PIV_FN(util_parse_metadata);
    PIV_FN(authenticate2);
    PIV_FN(verify);
    PIV_FN(util_generate_key);
    PIV_FN(import_private_key);
    PIV_FN(sign_data);
    PIV_FN(util_read_cert);
    PIV_FN(util_write_cert);
    PIV_FN(util_free);
#undef PIV_FN
    ykpiv_state* state = nullptr;
    uint32_t serial;
    uint8_t slot;
    ~Impl() { if (state) done(state); }
    void Match() {
        uint32_t actual = 0;
        Require(get_serial(state, &actual) == YKPIV_OK && actual == serial,
                "Unexpected PIV serial. Connect only the requested device.");
    }
    std::string Secret(const char* suffix) {
        const auto* path = std::getenv("CREDENTIALS_DIRECTORY");
        Require(path && *path == '/', "Missing PIV credentials directory.");
        auto s = Core::PrivateDirectory::Read(std::filesystem::path(path) /
            ("keyforge_piv-" + std::to_string(serial) + "-" + suffix), 128);
        while (!s.empty() && (s.back() == '\n' || s.back() == '\r')) s.pop_back();
        return s;
    }
    void Pin() {
        auto pin = Secret("pin");
        Wipe<std::string> clear{pin};
        Require(pin.size() >= 6 && pin.size() <= 8 && pin.find_first_not_of("0123456789") == std::string::npos,
                "Expected a 6-8 digit PIV PIN.");
        int tries = 0;
        Require(verify(state, pin.c_str(), &tries) == YKPIV_OK, "PIV PIN verification failed. No automatic retry.");
    }
};

PivDevice::PivDevice(uint32_t serial, unsigned char slot) : impl_(std::make_unique<Impl>()) {
    auto& d = *impl_;
    d.serial = serial;
    d.slot = slot;
    Require(d.init(&d.state, 0) == YKPIV_OK && d.connect(d.state, nullptr) == YKPIV_OK,
            "No PIV reader. Check PC/SC and the attached YubiKey.");
    d.Match();
}
PivDevice::~PivDevice() = default;

PivDevice::Key PivDevice::ReadPublic() {
    auto& d = *impl_;
    d.Match();
    unsigned char raw[2048]{};
    size_t size = sizeof(raw);
    const auto rc = d.get_metadata(d.state, d.slot, raw, &size);
    if (rc == YKPIV_KEY_ERROR) return Key(nullptr, EVP_PKEY_free);
    ykpiv_metadata m{};
    Require(rc == YKPIV_OK && size <= sizeof(raw) && d.util_parse_metadata(raw, size, &m) == YKPIV_OK &&
            m.algorithm == YKPIV_ALGO_ECCP256, "Expected PIV metadata and a P-256 key.");
    // Metadata contains the 0x86 public-point TLV on supported YubiKeys.
    const auto offset = m.pubkey_len == 67 && m.pubkey[0] == 0x86 && m.pubkey[1] == 65 ? 2u : 0u;
    Require(m.pubkey_len == 65 + offset && m.pubkey[offset] == 4, "Malformed PIV public point.");
    char curve[] = "prime256v1";
    OSSL_PARAM params[] = {OSSL_PARAM_construct_utf8_string(OSSL_PKEY_PARAM_GROUP_NAME, curve, 0),
        OSSL_PARAM_construct_octet_string(OSSL_PKEY_PARAM_PUB_KEY, m.pubkey + offset, 65), OSSL_PARAM_construct_end()};
    using Ctx = std::unique_ptr<EVP_PKEY_CTX, decltype(&EVP_PKEY_CTX_free)>;
    Ctx ctx(EVP_PKEY_CTX_new_from_name(nullptr, "EC", nullptr), EVP_PKEY_CTX_free);
    EVP_PKEY* key = nullptr;
    Require(ctx && EVP_PKEY_fromdata_init(ctx.get()) == 1 &&
            EVP_PKEY_fromdata(ctx.get(), &key, EVP_PKEY_PUBLIC_KEY, params) == 1, "Cannot load PIV public key.");
    Key result(key, EVP_PKEY_free);
    Ctx check(EVP_PKEY_CTX_new(key, nullptr), EVP_PKEY_CTX_free);
    Require(check && EVP_PKEY_public_check(check.get()) == 1, "Invalid PIV public key.");
    return result;
}

std::string PivDevice::Certificate() {
    auto& d = *impl_;
    uint8_t* data = nullptr;
    size_t len = 0;
    const auto rc = d.util_read_cert(d.state, d.slot, &data, &len);
    if (rc == YKPIV_INVALID_OBJECT) return {};
    Require(rc == YKPIV_OK && len <= 8192 && (!len || data), "Cannot read PIV certificate.");
    std::string cert;
    if (data) {
        cert.assign(reinterpret_cast<char*>(data), len);
        d.util_free(d.state, data);
    }
    return cert;
}

void PivDevice::Authorize() {
    auto& d = *impl_;
    d.Match();
    auto hex = d.Secret("management");
    Wipe<std::string> clear{hex};
    std::array<unsigned char, 32> key{};
    Wipe<decltype(key)> cleanse{key};
    Require(hex.size() == 32 || hex.size() == 48 || hex.size() == 64, "Invalid management key length.");
    for (size_t i = 0; i < hex.size(); ++i) {
        const auto n = OPENSSL_hexchar2int(hex[i]);
        Require(n >= 0, "Invalid management key.");
        key[i / 2] = static_cast<unsigned char>(key[i / 2] * 16 + n);
    }
    Require(d.authenticate2(d.state, key.data(), hex.size()/2) == YKPIV_OK, "PIV management authentication failed.");
    d.Pin();
}

void PivDevice::Create(EVP_PKEY* import) {
    auto& d = *impl_;
    Require(!ReadPublic() && Certificate().empty(), "Only an empty PIV slot may receive a new key.");
    d.Match();
    if (import) {
        std::array<unsigned char, 32> bytes{};
        Wipe<decltype(bytes)> clear{bytes};
        BIGNUM* value = nullptr;
        Require(EVP_PKEY_get_bn_param(import, OSSL_PKEY_PARAM_PRIV_KEY, &value) == 1, "Invalid import.");
        std::unique_ptr<BIGNUM, decltype(&BN_clear_free)> num(value, BN_clear_free);
        Require(BN_bn2binpad(value, bytes.data(), bytes.size()) == 32 &&
                d.import_private_key(d.state, d.slot, YKPIV_ALGO_ECCP256, nullptr, 0, nullptr, 0, nullptr, 0,
                    nullptr, 0, nullptr, 0, bytes.data(), bytes.size(), YKPIV_PINPOLICY_ALWAYS,
                    YKPIV_TOUCHPOLICY_ALWAYS) == YKPIV_OK, "PIV import failed. Inspect before retry.");
    } else {
        uint8_t* point = nullptr;
        size_t len = 0;
        const auto rc = d.util_generate_key(d.state, d.slot, YKPIV_ALGO_ECCP256, YKPIV_PINPOLICY_ALWAYS,
            YKPIV_TOUCHPOLICY_ALWAYS, nullptr, nullptr, nullptr, nullptr, &point, &len);
        if (point) d.util_free(d.state, point);
        Require(rc == YKPIV_OK && len == 65, "PIV key generation failed. Inspect before retry.");
    }
}

std::string PivDevice::Sign(const std::string& data) {
    auto& d = *impl_;
    std::array<unsigned char, 32> digest{};
    unsigned size = 0;
    Require(EVP_Digest(data.data(), data.size(), digest.data(), &size, EVP_sha256(), nullptr) == 1 &&
            size == digest.size(), "PIV request digest failed.");
    unsigned char signature[128]{};
    size_t len = sizeof(signature);
    d.Match();
    d.Pin();
    Require(d.sign_data(d.state, digest.data(), size, signature, &len, YKPIV_ALGO_ECCP256, d.slot) == YKPIV_OK &&
            len <= sizeof(signature), "PIV proof failed. Check touch and PIN policy.");
    return {reinterpret_cast<const char*>(signature), len};
}

void PivDevice::Install(std::string der) {
    auto& d = *impl_;
    d.Match();
    Require(d.util_write_cert(d.state, d.slot, reinterpret_cast<uint8_t*>(der.data()), der.size(), 0) == YKPIV_OK &&
            Certificate() == der, "PIV certificate write or readback failed. Inspect and resume.");
}
}
#endif
