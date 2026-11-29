#pragma once

#include "json.hpp"

#include <cstdint>
#include <stdexcept>
#include <string>
#include <string_view>

namespace NovaStorage {

using Json = nlohmann::json;
inline constexpr std::int64_t MaximumInteger = 9007199254740991;
inline constexpr std::size_t MaximumValueBytes = 65536;
inline constexpr std::size_t MaximumRequestBytes = MaximumValueBytes + 2048;
inline constexpr auto ApplicationSchemaVersion = 1;

struct Fault : std::runtime_error {
    Fault(int status, const char* code);
    int status;
};

struct Target {
    std::string shard;
    std::string application;
    std::string account;
};

struct ObjectRequest {
    Target target;
    std::string key;
};

struct WriteRequest {
    ObjectRequest object;
    std::int64_t expectedRevision;
    Json value;
};

struct GrantRequest {
    Target target;
    std::string grant;
    std::string item;
    std::int64_t quantity;
};

Json ParseJson(std::string_view text, std::size_t limit = MaximumRequestBytes);
ObjectRequest ParseRead(const Json& request);
WriteRequest ParseWrite(const Json& request);
GrantRequest ParseGrant(const Json& request);
Json Envelope(Json data);
bool IsBase64Url(std::string_view text);
bool IsBearer(std::string_view text);
bool IsApplicationId(std::string_view text);
bool IsItemId(std::string_view text);

} // namespace NovaStorage
