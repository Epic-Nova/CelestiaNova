#pragma once

#include "NetworkDashboard.h"
#include <cstdint>
#include <set>

namespace AegisDashboard::Infrastructure {

constexpr std::size_t MaxBody = 2048;
constexpr std::size_t UploadBody = 16384;

bool IsDigest(std::string_view value);
bool IsControlBody(std::string_view body);
unsigned UploadBackoffSeconds(const Core::SecureHttpsResponse& response, unsigned retries);
struct Archive {
    std::string data, format, digest;
    std::size_t offset = 0;
    static Archive Read(const std::string& path);
    Json Chunk(const std::string& id) const;
    void Advance(const Json& response);
};

struct Input {
    std::string id, label, type, value;
    bool required = false;
    std::optional<std::int64_t> min, max;
    std::vector<std::string> options;
};
struct Command {
    std::string id, label;
    bool download = false, danger = false;
    std::vector<Input> fields;
};
struct Resource {
    std::string id, name, section, network, kind, status, detail;
    std::vector<std::pair<std::string, std::string>> attributes;
    std::vector<Command> actions;
};
struct ResourceMenu {
    std::string id, label, description, empty, state;
};
struct Inventory {
    std::vector<ResourceMenu> sections;
    std::vector<std::pair<std::string, std::string>> networks;
    Json scope;
    std::vector<Resource> resources;
    std::set<std::string> ids;
    std::size_t cursor = 0;
    void Append(const Json& page);
};

struct Review {
    std::string ticket, preview;
};
Review ReadReview(const Json& response);
std::string Message(const Json& response);
std::string Error(unsigned long status);
Json Submission(const Resource& resource, const Command& action, const std::vector<std::string>& values);

// Unwrap only public certificates or a per-device WireGuard configuration.
// The download root is local. No writable path is provided by an extension.
std::string SaveArtifact(Json& response);

} // namespace AegisDashboard::Infrastructure
