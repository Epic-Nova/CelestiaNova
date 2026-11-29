#include "SigningMaterial.h"

#include <json.hpp>
#include <openssl/bn.h>
#include <openssl/core_names.h>
#include <openssl/evp.h>

#include <algorithm>
#include <array>
#include <fstream>
#include <memory>
#include <stdexcept>
#include <utility>
#include <vector>

namespace KeyForge {
namespace {
using Json = nlohmann::json;
namespace fs = std::filesystem;

constexpr std::array Components{
    std::pair{"n", OSSL_PKEY_PARAM_RSA_N}, std::pair{"e", OSSL_PKEY_PARAM_RSA_E},
    std::pair{"d", OSSL_PKEY_PARAM_RSA_D}, std::pair{"p", OSSL_PKEY_PARAM_RSA_FACTOR1},
    std::pair{"q", OSSL_PKEY_PARAM_RSA_FACTOR2}, std::pair{"dp", OSSL_PKEY_PARAM_RSA_EXPONENT1},
    std::pair{"dq", OSSL_PKEY_PARAM_RSA_EXPONENT2}, std::pair{"qi", OSSL_PKEY_PARAM_RSA_COEFFICIENT1},
};

std::string Base64Url(const unsigned char* data, int size) {
    std::string result(4 * ((size + 2) / 3) + 1, '\0');
    const int written = EVP_EncodeBlock(reinterpret_cast<unsigned char*>(result.data()), data, size);
    if (written <= 0) throw std::runtime_error("Signing key encoding failed.");
    result.resize(written);
    std::replace(result.begin(), result.end(), '+', '-');
    std::replace(result.begin(), result.end(), '/', '_');
    while (!result.empty() && result.back() == '=') result.pop_back();
    return result;
}

Json CreateSigningJwk() {
    const std::unique_ptr<EVP_PKEY, decltype(&EVP_PKEY_free)> key(
        EVP_PKEY_Q_keygen(nullptr, nullptr, "RSA", std::size_t{2048}), EVP_PKEY_free);
    if (!key) throw std::runtime_error("Signing key generation failed.");

    Json jwk{{"kty", "RSA"}, {"alg", "PS512"}, {"use", "sig"}};
    for (const auto& [component, parameter] : Components) {
        BIGNUM* number = nullptr;
        const bool found = EVP_PKEY_get_bn_param(key.get(), parameter, &number) == 1;
        const std::unique_ptr<BIGNUM, decltype(&BN_clear_free)> value(number, BN_clear_free);
        if (!found || !value) throw std::runtime_error("Signing key component is unavailable.");
        std::vector<unsigned char> bytes(BN_num_bytes(value.get()));
        if (BN_bn2bin(value.get(), bytes.data()) <= 0) throw std::runtime_error("Signing key component could not be exported.");
        jwk[component] = Base64Url(bytes.data(), static_cast<int>(bytes.size()));
        OPENSSL_cleanse(bytes.data(), bytes.size());
    }

    const std::string thumbprint = Json{{"e", jwk["e"]}, {"kty", "RSA"}, {"n", jwk["n"]}}.dump();
    std::array<unsigned char, EVP_MAX_MD_SIZE> digest{};
    unsigned int size = 0;
    if (EVP_Digest(thumbprint.data(), thumbprint.size(), digest.data(), &size, EVP_sha256(), nullptr) != 1) {
        throw std::runtime_error("Signing key identifier could not be generated.");
    }
    jwk["kid"] = Base64Url(digest.data(), static_cast<int>(size));
    return jwk;
}

Json ReadJwk(const fs::path& path) {
    if (!fs::is_regular_file(fs::symlink_status(path)) || fs::file_size(path) > 16'384) {
        throw std::runtime_error("Existing signing key file is invalid.");
    }
    std::ifstream stream(path, std::ios::binary);
    const auto jwk = Json::parse(stream, nullptr, false);
    const auto hasComponent = [&jwk](const char* name) {
        if (!jwk.contains(name) || !jwk[name].is_string()) return false;
        const auto& value = jwk[name].get_ref<const std::string&>();
        return !value.empty() && value.find_first_not_of("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_") == std::string::npos;
    };
    if (!jwk.is_object() || jwk.value("kty", "") != "RSA" || jwk.value("alg", "") != "PS512" || jwk.value("use", "") != "sig"
        || !hasComponent("kid") || !std::all_of(Components.begin(), Components.end(), [&](const auto& item) { return hasComponent(item.first); })) {
        throw std::runtime_error("Existing signing key file is invalid.");
    }
    return jwk;
}

class FileTransaction {
public:
    explicit FileTransaction(const fs::path& directory) : staging_(directory / ".keyforge-signing-lock") {
        if (!fs::create_directory(staging_)) throw std::runtime_error("Another signing initialization is in progress.");
        try {
            fs::permissions(staging_, fs::perms::owner_all, fs::perm_options::replace);
        } catch (...) {
            std::error_code error;
            fs::remove(staging_, error);
            throw;
        }
    }
    ~FileTransaction() {
        std::error_code error;
        fs::remove(staging_ / "material", error);
        fs::remove(staging_, error);
    }
    void Write(const fs::path& target, const Json& document) const {
        const auto pending = staging_ / "material";
        {
            std::ofstream stream(pending, std::ios::binary | std::ios::trunc);
            if (!stream) throw std::runtime_error("Protected signing material could not be written.");
            fs::permissions(pending, fs::perms::owner_read | fs::perms::owner_write, fs::perm_options::replace);
            stream << document.dump() << '\n';
            stream.close();
            if (!stream) throw std::runtime_error("Protected signing material could not be written.");
        }
        fs::rename(pending, target);
    }
private:
    fs::path staging_;
};
} // namespace

void ProvisionSigningMaterial(const fs::path& directory) {
    if (!fs::is_directory(directory)) throw std::runtime_error("Signing material directory does not exist.");
    const FileTransaction transaction(directory);
    const auto privatePath = directory / "auth-jwk.json";
    const auto publicPath = directory / "auth-jwks.json";
    const bool initialized = fs::exists(fs::symlink_status(privatePath));
    const auto privateJwk = initialized ? ReadJwk(privatePath) : CreateSigningJwk();
    Json publicJwk = Json::object();
    for (const auto* key : {"kty", "n", "e", "kid", "alg", "use"}) publicJwk[key] = privateJwk[key];
    if (!initialized) transaction.Write(privatePath, privateJwk);
    std::ifstream current(publicPath, std::ios::binary);
    const Json expected{{"keys", Json::array({publicJwk})}};
    if (!fs::is_regular_file(fs::symlink_status(publicPath)) || fs::file_size(publicPath) > 16'384
        || Json::parse(current, nullptr, false) != expected) {
        current.close();
        transaction.Write(publicPath, expected);
    }
}
} // namespace KeyForge
