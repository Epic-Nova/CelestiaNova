#pragma once

#include "json.hpp"

#include <cstdint>
#include <filesystem>
#include <functional>
#include <mutex>
#include <stdexcept>
#include <string>
#include <string_view>

namespace Gateway {

using Json = nlohmann::ordered_json;
inline constexpr int Version = 1;
inline constexpr int SchemaVersion = 1;
inline constexpr std::int64_t MaxSafeInteger = 9007199254740991;

struct Fault : std::runtime_error {
    Fault(int status, const char* code, const char* message, Json details = nullptr);
    int status;
    const char* code;
    Json details;
};

Json ErrorBody(const Fault& fault);
bool IsShardIdentifier(std::string_view value);
bool IsBase64Url(std::string_view value);
const Json& ConfigurationSchema();
const Json& StateSchema();
bool Conforms(const Json& value, const Json& schema);
const Json& MappingRegistry();

class StateStore {
public:
    explicit StateStore(std::filesystem::path directory);
    Json Get(std::string_view shard);
    Json Set(std::string_view shard, std::int64_t expectedRevision, const Json& configuration);

private:
    Json Read(const std::filesystem::path& path) const;
    std::filesystem::path PathFor(std::string_view shard) const;
    std::filesystem::path directory_;
    std::mutex mutex_;
};

using WorkloadVerifier = std::function<bool(std::string_view bearer, std::string_view shard, std::string_view capability)>;

Json ExecuteCall(std::string_view surface, const Json& envelope, std::string_view bearer,
                 const WorkloadVerifier& verify, StateStore& state);

} // namespace Gateway
