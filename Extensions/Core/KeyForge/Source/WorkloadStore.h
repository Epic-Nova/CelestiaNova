#pragma once

#include "WorkloadCrypto.h"

#include <filesystem>
#include <mutex>

namespace KeyForge::Workload {

struct WorkloadIdentity {
    std::string Shard;
    std::string Instance;
    std::string Peer;
};

std::string ReadBoundedFile(const std::filesystem::path& path, std::size_t maxBytes);
bool ValidShard(std::string_view value);
bool ValidInstance(std::string_view value);

class WorkloadStore {
public:
    WorkloadStore(std::filesystem::path path, std::string_view rootKey);
    ~WorkloadStore();

    Json Enroll(const WorkloadIdentity& identity);
    Json Register(const WorkloadIdentity& identity, std::string_view ticket);
    Json Authorize(const WorkloadIdentity& identity);
    bool Active(const WorkloadIdentity& identity, std::string_view kid);
    Json Heartbeat(const WorkloadIdentity& identity, std::string_view lease);
    bool Terminate(const WorkloadIdentity& identity, std::string_view lease);
    std::string Decrypt(const WorkloadIdentity& identity, std::string_view lease, std::string_view ciphertext);
    Json AccessValue(const WorkloadIdentity& identity, std::string_view kid, const std::string& name, const Json* value, int& status);

private:
    struct StateLock;
    const Json* Current(const WorkloadIdentity& identity) const;
    const Json* Lease(const WorkloadIdentity& identity, std::string_view lease) const;
    void CommitRegistry(Json next);

    std::mutex Mutex_;
    std::filesystem::path RegistryPath_;
    std::filesystem::path KeyValuePath_;
    std::unique_ptr<StateLock> Lock_;
    std::string InstanceEncryptionKey_;
    std::string LeaseKey_;
    std::string ValueEncryptionKey_;
    Json Registry_;
    Json KeyValues_;
};

} // namespace KeyForge::Workload
