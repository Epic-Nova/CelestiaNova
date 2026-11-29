#include "WorkloadCrypto.h"

#include <openssl/bn.h>
#include <openssl/core_names.h>
#include <openssl/crypto.h>
#include <openssl/hmac.h>
#include <openssl/param_build.h>
#include <openssl/pem.h>
#include <openssl/rand.h>
#include <openssl/rsa.h>

#include <algorithm>
#include <array>
#include <stdexcept>

namespace KeyForge::Workload {
namespace {

void Require(bool condition) {
    if (!condition) throw std::runtime_error("KeyForge cryptographic operation failed");
}

std::string Hex(std::string_view bytes) {
    constexpr std::string_view digits = "0123456789abcdef";
    std::string result;
    result.reserve(2 * bytes.size());
    for (const unsigned char byte : bytes) {
        result.push_back(digits[byte >> 4]);
        result.push_back(digits[byte & 15]);
    }
    return result;
}

class ClearOnExit {
public:
    explicit ClearOnExit(std::string& bytes) : Bytes_(bytes) {}
    ~ClearOnExit() { OPENSSL_cleanse(Bytes_.data(), Bytes_.size()); }
private:
    std::string& Bytes_;
};

std::string DecryptGcm(std::string_view key, std::string_view iv, std::string_view tag,
                       std::string_view ciphertext, std::string_view aad) {
    Require(key.size() == 32 && iv.size() == 12 && tag.size() == 16);
    const std::unique_ptr<EVP_CIPHER_CTX, decltype(&EVP_CIPHER_CTX_free)> ctx(EVP_CIPHER_CTX_new(), EVP_CIPHER_CTX_free);
    Require(ctx && EVP_DecryptInit_ex(ctx.get(), EVP_aes_256_gcm(), nullptr,
        reinterpret_cast<const unsigned char*>(key.data()), reinterpret_cast<const unsigned char*>(iv.data())) == 1);
    int length = 0;
    Require(EVP_DecryptUpdate(ctx.get(), nullptr, &length, reinterpret_cast<const unsigned char*>(aad.data()),
        static_cast<int>(aad.size())) == 1);
    std::string result(ciphertext.size() + 16, '\0');
    ClearOnExit clear(result);
    int written = 0;
    Require(EVP_DecryptUpdate(ctx.get(), reinterpret_cast<unsigned char*>(result.data()), &written,
        reinterpret_cast<const unsigned char*>(ciphertext.data()), static_cast<int>(ciphertext.size())) == 1);
    std::array<char, 16> authenticationTag{};
    std::copy(tag.begin(), tag.end(), authenticationTag.begin());
    Require(EVP_CIPHER_CTX_ctrl(ctx.get(), EVP_CTRL_GCM_SET_TAG, static_cast<int>(authenticationTag.size()), authenticationTag.data()) == 1);
    Require(EVP_DecryptFinal_ex(ctx.get(), reinterpret_cast<unsigned char*>(result.data() + written), &length) == 1);
    return result.substr(0, written + length);
}

std::string BioContents(BIO* bio) {
    char* data = nullptr;
    const auto length = BIO_get_mem_data(bio, &data);
    Require(length > 0 && data);
    return {data, static_cast<std::size_t>(length)};
}

} // namespace

std::string RandomBytes(std::size_t length) {
    std::string result(length, '\0');
    Require(RAND_bytes(reinterpret_cast<unsigned char*>(result.data()), static_cast<int>(length)) == 1);
    return result;
}

std::string RandomBase64Url(std::size_t length) {
    auto bytes = RandomBytes(length);
    const ClearOnExit clear(bytes);
    return EncodeBase64Url(bytes);
}

std::string RandomId() {
    auto bytes = RandomBytes(16);
    bytes[6] = (bytes[6] & 15) | 64;
    bytes[8] = (bytes[8] & 63) | 128;
    const auto hex = Hex(bytes);
    return hex.substr(0, 8) + "-" + hex.substr(8, 4) + "-" + hex.substr(12, 4) + "-" + hex.substr(16, 4) + "-" + hex.substr(20);
}

std::string EncodeBase64Url(std::string_view bytes) {
    if (bytes.empty()) return {};
    std::string encoded(4 * ((bytes.size() + 2) / 3) + 1, '\0');
    encoded.resize(EVP_EncodeBlock(reinterpret_cast<unsigned char*>(encoded.data()),
        reinterpret_cast<const unsigned char*>(bytes.data()), static_cast<int>(bytes.size())));
    encoded.resize(encoded.find_last_not_of('=') + 1);
    for (char& character : encoded) {
        if (character == '+') character = '-';
        if (character == '/') character = '_';
    }
    return encoded;
}

std::string DecodeBase64Url(std::string_view encoded) {
    if (encoded.empty()) return {};
    Require(encoded.size() % 4 != 1 && encoded.find_first_not_of("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_") == std::string_view::npos);
    std::string padded(encoded);
    for (char& character : padded) {
        if (character == '-') character = '+';
        if (character == '_') character = '/';
    }
    const auto padding = (4 - padded.size() % 4) % 4;
    padded.append(padding, '=');
    std::string result(padded.size() / 4 * 3, '\0');
    const auto length = EVP_DecodeBlock(reinterpret_cast<unsigned char*>(result.data()),
        reinterpret_cast<const unsigned char*>(padded.data()), static_cast<int>(padded.size()));
    Require(length >= 0 && static_cast<std::size_t>(length) >= padding);
    result.resize(static_cast<std::size_t>(length) - padding);
    Require(EncodeBase64Url(result) == encoded);
    return result;
}

std::array<char, 32> DigestSha256(std::string_view data) {
    std::array<char, 32> digest{};
    unsigned int length = 0;
    Require(EVP_Digest(data.data(), data.size(), reinterpret_cast<unsigned char*>(digest.data()),
        &length, EVP_sha256(), nullptr) == 1 && length == digest.size());
    return digest;
}

std::string DigestHex(std::string_view data) {
    const auto digest = DigestSha256(data);
    return Hex({digest.data(), digest.size()});
}

std::string Hmac(std::string_view key, std::string_view data) {
    std::array<unsigned char, EVP_MAX_MD_SIZE> digest{};
    unsigned int length = 0;
    Require(::HMAC(EVP_sha256(), key.data(), static_cast<int>(key.size()),
        reinterpret_cast<const unsigned char*>(data.data()), data.size(), digest.data(), &length) && length == 32);
    const std::string result(reinterpret_cast<const char*>(digest.data()), length);
    OPENSSL_cleanse(digest.data(), digest.size());
    return result;
}

bool Equal(std::string_view left, std::string_view right) {
    return left.size() == right.size() && CRYPTO_memcmp(left.data(), right.data(), left.size()) == 0;
}

std::vector<std::string_view> SplitCompact(std::string_view encoded, std::size_t count) {
    std::vector<std::string_view> parts;
    for (;;) {
        const auto dot = encoded.find('.');
        parts.push_back(encoded.substr(0, dot));
        Require(!parts.back().empty() && parts.size() <= count);
        if (dot == std::string_view::npos) break;
        encoded.remove_prefix(dot + 1);
    }
    Require(parts.size() == count);
    return parts;
}

Json Seal(std::string_view key, std::string_view plaintext, std::string_view aad) {
    Require(key.size() == 32);
    const auto iv = RandomBytes(12);
    const std::unique_ptr<EVP_CIPHER_CTX, decltype(&EVP_CIPHER_CTX_free)> ctx(EVP_CIPHER_CTX_new(), EVP_CIPHER_CTX_free);
    Require(ctx && EVP_EncryptInit_ex(ctx.get(), EVP_aes_256_gcm(), nullptr,
        reinterpret_cast<const unsigned char*>(key.data()), reinterpret_cast<const unsigned char*>(iv.data())) == 1);
    int length = 0;
    Require(EVP_EncryptUpdate(ctx.get(), nullptr, &length, reinterpret_cast<const unsigned char*>(aad.data()),
        static_cast<int>(aad.size())) == 1);
    std::string ciphertext(plaintext.size() + 16, '\0');
    int written = 0;
    Require(EVP_EncryptUpdate(ctx.get(), reinterpret_cast<unsigned char*>(ciphertext.data()), &written,
        reinterpret_cast<const unsigned char*>(plaintext.data()), static_cast<int>(plaintext.size())) == 1);
    Require(EVP_EncryptFinal_ex(ctx.get(), reinterpret_cast<unsigned char*>(ciphertext.data() + written), &length) == 1);
    ciphertext.resize(written + length);
    std::string tag(16, '\0');
    Require(EVP_CIPHER_CTX_ctrl(ctx.get(), EVP_CTRL_GCM_GET_TAG, static_cast<int>(tag.size()), tag.data()) == 1);
    return Json::array({EncodeBase64Url(iv), EncodeBase64Url(tag), EncodeBase64Url(ciphertext)});
}

std::string Open(std::string_view key, const Json& sealed, std::string_view aad) {
    Require(sealed.is_array() && sealed.size() == 3);
    return DecryptGcm(key, DecodeBase64Url(sealed[0].get<std::string>()), DecodeBase64Url(sealed[1].get<std::string>()),
        DecodeBase64Url(sealed[2].get<std::string>()), aad);
}

std::pair<std::string, std::string> GenerateInstanceKeys() {
    Key key(EVP_PKEY_Q_keygen(nullptr, nullptr, "RSA", std::size_t{2048}), EVP_PKEY_free);
    const std::unique_ptr<BIO, decltype(&BIO_free)> privateBio(BIO_new(BIO_s_mem()), BIO_free);
    const std::unique_ptr<BIO, decltype(&BIO_free)> publicBio(BIO_new(BIO_s_mem()), BIO_free);
    Require(key && privateBio && publicBio && PEM_write_bio_PrivateKey(privateBio.get(), key.get(), nullptr, nullptr, 0, nullptr, nullptr) == 1
        && PEM_write_bio_PUBKEY(publicBio.get(), key.get()) == 1);
    auto privatePem = BioContents(privateBio.get());
    ClearOnExit clear(privatePem);
    char* data = nullptr;
    const auto length = BIO_get_mem_data(privateBio.get(), &data);
    if (data && length > 0) OPENSSL_cleanse(data, static_cast<std::size_t>(length));
    return {privatePem, BioContents(publicBio.get())};
}

std::string UnwrapJwe(const Json& sealed, std::string_view storageKey, std::string_view kid, std::string_view jwe) {
    Require(jwe.size() <= 24000);
    const auto parts = SplitCompact(jwe, 5);
    const auto header = Json::parse(DecodeBase64Url(parts[0]));
    Require(header.is_object() && header.value("alg", "") == "RSA-OAEP-256" && header.value("enc", "") == "A256GCM"
        && header.value("cty", "") == "JWT" && header.value("kid", "") == kid && !header.contains("crit"));
    auto privatePem = Open(storageKey, sealed, kid);
    ClearOnExit clearPrivate(privatePem);
    const std::unique_ptr<BIO, decltype(&BIO_free)> input(BIO_new_mem_buf(privatePem.data(), static_cast<int>(privatePem.size())), BIO_free);
    Require(static_cast<bool>(input));
    Key key(PEM_read_bio_PrivateKey(input.get(), nullptr, nullptr, nullptr), EVP_PKEY_free);
    const std::unique_ptr<EVP_PKEY_CTX, decltype(&EVP_PKEY_CTX_free)> ctx(key ? EVP_PKEY_CTX_new(key.get(), nullptr) : nullptr, EVP_PKEY_CTX_free);
    Require(ctx && EVP_PKEY_decrypt_init(ctx.get()) == 1 && EVP_PKEY_CTX_set_rsa_padding(ctx.get(), RSA_PKCS1_OAEP_PADDING) == 1 &&
        EVP_PKEY_CTX_set_rsa_oaep_md(ctx.get(), EVP_sha256()) == 1 && EVP_PKEY_CTX_set_rsa_mgf1_md(ctx.get(), EVP_sha256()) == 1);
    const auto encryptedKey = DecodeBase64Url(parts[1]);
    std::string contentKey(EVP_PKEY_get_size(key.get()), '\0');
    ClearOnExit clearKey(contentKey);
    auto contentKeyLength = contentKey.size();
    Require(EVP_PKEY_decrypt(ctx.get(), reinterpret_cast<unsigned char*>(contentKey.data()), &contentKeyLength,
        reinterpret_cast<const unsigned char*>(encryptedKey.data()), encryptedKey.size()) == 1 && contentKeyLength == 32);
    return DecryptGcm(std::string_view(contentKey).substr(0, contentKeyLength), DecodeBase64Url(parts[2]),
        DecodeBase64Url(parts[4]), DecodeBase64Url(parts[3]), parts[0]);
}

Key ImportPublicJwk(const Json& jwk) {
    Require(jwk.value("kty", "") == "RSA" && jwk.value("use", "") == "sig" && jwk.value("alg", "") == "PS512");
    for (const char* name : {"d", "p", "q", "dp", "dq", "qi", "oth"}) Require(!jwk.contains(name));
    const auto n = DecodeBase64Url(jwk.at("n").get<std::string>());
    const auto e = DecodeBase64Url(jwk.at("e").get<std::string>());
    Require(!n.empty() && n.size() <= 1024 && !e.empty() && e.size() <= 8 && n.front() != '\0' && e.front() != '\0');
    const std::unique_ptr<BIGNUM, decltype(&BN_free)> modulus(BN_bin2bn(reinterpret_cast<const unsigned char*>(n.data()), static_cast<int>(n.size()), nullptr), BN_free);
    const std::unique_ptr<BIGNUM, decltype(&BN_free)> exponent(BN_bin2bn(reinterpret_cast<const unsigned char*>(e.data()), static_cast<int>(e.size()), nullptr), BN_free);
    const std::unique_ptr<OSSL_PARAM_BLD, decltype(&OSSL_PARAM_BLD_free)> builder(OSSL_PARAM_BLD_new(), OSSL_PARAM_BLD_free);
    Require(modulus && exponent && builder && BN_num_bits(modulus.get()) >= 2048 && BN_is_odd(exponent.get()) && BN_num_bits(exponent.get()) >= 2);
    Require(OSSL_PARAM_BLD_push_BN(builder.get(), OSSL_PKEY_PARAM_RSA_N, modulus.get()) == 1 &&
        OSSL_PARAM_BLD_push_BN(builder.get(), OSSL_PKEY_PARAM_RSA_E, exponent.get()) == 1);
    const std::unique_ptr<OSSL_PARAM, decltype(&OSSL_PARAM_free)> params(OSSL_PARAM_BLD_to_param(builder.get()), OSSL_PARAM_free);
    const std::unique_ptr<EVP_PKEY_CTX, decltype(&EVP_PKEY_CTX_free)> ctx(EVP_PKEY_CTX_new_from_name(nullptr, "RSA", nullptr), EVP_PKEY_CTX_free);
    EVP_PKEY* imported = nullptr;
    Require(ctx && params && EVP_PKEY_fromdata_init(ctx.get()) == 1 &&
        EVP_PKEY_fromdata(ctx.get(), &imported, EVP_PKEY_PUBLIC_KEY, params.get()) == 1 && imported);
    return Key(imported, EVP_PKEY_free);
}

bool VerifyPs512(EVP_PKEY* key, std::string_view payload, std::string_view signature) {
    const std::unique_ptr<EVP_MD_CTX, decltype(&EVP_MD_CTX_free)> ctx(EVP_MD_CTX_new(), EVP_MD_CTX_free);
    EVP_PKEY_CTX* options = nullptr;
    return ctx && key && EVP_DigestVerifyInit(ctx.get(), &options, EVP_sha512(), nullptr, key) == 1 &&
        EVP_PKEY_CTX_set_rsa_padding(options, RSA_PKCS1_PSS_PADDING) == 1 &&
        EVP_PKEY_CTX_set_rsa_pss_saltlen(options, RSA_PSS_SALTLEN_DIGEST) == 1 &&
        EVP_PKEY_CTX_set_rsa_mgf1_md(options, EVP_sha512()) == 1 &&
        EVP_DigestVerify(ctx.get(), reinterpret_cast<const unsigned char*>(signature.data()), signature.size(),
            reinterpret_cast<const unsigned char*>(payload.data()), payload.size()) == 1;
}

} // namespace KeyForge::Workload
