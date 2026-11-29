#pragma once

#if defined(__linux__)

#include "StorageProtocol.h"

#include <filesystem>
#include <memory>
#include <optional>

namespace NovaStorage {

struct ObjectRecord {
    std::int64_t revision;
    Json value;
};

struct DefinitionStamp {
    std::string reference;
    std::string version;
    std::string sha256;
};

struct GrantReceipt {
    std::int64_t balance;
    std::int64_t revision;
    std::optional<DefinitionStamp> definition;
};

class Store {
public:
    explicit Store(const std::filesystem::path& directory);
    ~Store();

    std::optional<ObjectRecord> Read(const ObjectRequest& input);
    ObjectRecord Write(const WriteRequest& input);
    std::optional<GrantReceipt> ReplayGrant(const GrantRequest& input);
    GrantReceipt Grant(const GrantRequest& input, std::optional<DefinitionStamp> definition = std::nullopt);

private:
    struct Database;
    std::unique_ptr<Database> database_;
};

} // namespace NovaStorage

#endif
