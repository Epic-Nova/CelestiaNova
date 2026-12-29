#pragma once

#include "MeshRegistrySnapshot.h"

#include <functional>
#include <memory>
#include <string>

namespace MeshCore {

// Only the authenticated, voting/worker heartbeat can supply this callback.
struct HeartbeatSource {
    std::string node;
    std::string origin;
    std::function<std::optional<MeshElection>()> read;
};

class MeshRegistrySync {
public:
    enum class Status { Starting, Unavailable, Primary, Replica };

    MeshRegistrySync(const std::string& config, const std::string& source, HeartbeatSource heartbeat = {});
    ~MeshRegistrySync();

    Status GetStatus() const;

private:
    struct Worker;
    std::unique_ptr<Worker> worker_;
};

} // namespace MeshCore
