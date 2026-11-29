#pragma once

#include <json.hpp>
#include <openssl/evp.h>

#include <array>
#include <memory>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace KeyForge::Workload {

using Key = std::unique_ptr<EVP_PKEY, decltype(&EVP_PKEY_free)>;
using Json = nlohmann::json;

std::string RandomBytes(std::size_t length);
std::string RandomBase64Url(std::size_t length);
std::string RandomId();
std::string EncodeBase64Url(std::string_view bytes);
std::string DecodeBase64Url(std::string_view encoded);
std::array<char, 32> DigestSha256(std::string_view data);
std::string DigestHex(std::string_view data);
std::string Hmac(std::string_view key, std::string_view data);
bool Equal(std::string_view left, std::string_view right);
std::vector<std::string_view> SplitCompact(std::string_view encoded, std::size_t count);

Json Seal(std::string_view key, std::string_view plaintext, std::string_view associatedData);
std::string Open(std::string_view key, const Json& sealed, std::string_view associatedData);
std::pair<std::string, std::string> GenerateInstanceKeys();
std::string UnwrapJwe(const Json& sealed, std::string_view storageKey, std::string_view kid, std::string_view jwe);
Key ImportPublicJwk(const Json& jwk);
bool VerifyPs512(EVP_PKEY* key, std::string_view payload, std::string_view signature);

} // namespace KeyForge::Workload
