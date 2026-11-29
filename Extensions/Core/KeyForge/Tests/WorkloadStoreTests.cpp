#include "../Source/WorkloadStore.h"

#include <chrono>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <stdexcept>

using namespace KeyForge::Workload;

namespace {

void Check(bool success, const char* message) {
    if (!success) throw std::runtime_error(message);
}

void WithNodeState(const std::filesystem::path& directory, const WorkloadIdentity& identity) {
    const auto now = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::system_clock::now().time_since_epoch()).count();
    const auto registryId = Json::array({identity.Shard, identity.Instance}).dump();
    const auto valueId = Json::array({identity.Shard, "app.compatibility"}).dump();
    std::ofstream registry(directory / "registry.json");
    registry << Json({{"version", 1}, {"enrollments", Json::object()}, {"instances", {
        {registryId, {{"key_id", "node-fixture"}, {"expires_at", now + 600000}, {"ip", identity.Peer}}}
    }}}).dump();
    Check(static_cast<bool>(registry), "Fixture registry could not be written");

    // Produced by Node createHmac/createCipheriv from the v1 KVS format.
    std::ofstream kvs(directory / "kvs.json");
    kvs << Json({{"version", 1}, {"entries", {{valueId, Json::array({
        "FxcXFxcXFxcXFxcX", "yYnoJynj97VjPBed8SXSpQ", "JmLF7IeEdpmnrnUdqQ1E9Lz1krY"
    })}}}}).dump();
    Check(static_cast<bool>(kvs), "Fixture KVS could not be written");
}

} // namespace

int main(int argc, char** argv) {
    try {
        Check(argc == 2, "Provide a dedicated empty test directory");
        const std::filesystem::path directory(argv[1]);
        Check(std::filesystem::is_directory(directory) && std::filesystem::is_empty(directory), "Test directory must be empty");
        const WorkloadIdentity fixture{"fixture.shard", "node-instance", "192.0.2.1"};
        WithNodeState(directory, fixture);
        const std::string rootKey(32, '\x13');
        const auto registry = directory / "registry.json";
        std::string kid;
        std::string lease;
        const WorkloadIdentity workload{"fixture.shard", "native-instance", "192.0.2.2"};
        {
            WorkloadStore state(registry, rootKey);
            int status = 200;
            const auto inherited = state.AccessValue(fixture, "node-fixture", "app.compatibility", nullptr, status);
            Check(status == 200 && inherited.at("value") == Json({{"origin", "node-v1"}}), "Could not read Node v1 encrypted state");
            bool concurrentOpen = false;
            try {
                WorkloadStore other(registry, rootKey);
                concurrentOpen = true;
            } catch (const std::runtime_error&) {}
            Check(!concurrentOpen, "Multiple state writers were admitted");

            const auto token = state.Enroll(workload).at("enrollment_token").get<std::string>();
            Check(state.Enroll(workload).is_null(), "Duplicate enrollment admitted");
            const auto registered = state.Register(workload, token);
            kid = registered.at("key_id").get<std::string>();
            lease = registered.at("lease_token").get<std::string>();
            Check(state.Register(workload, token) == registered, "Same-peer retry was not idempotent");
            auto otherPeer = workload;
            otherPeer.Peer = "192.0.2.3";
            Check(state.Register(otherPeer, token).is_null() && state.Authorize(otherPeer).is_null(), "Peer mismatch admitted");
            Check(state.Authorize(workload).value("key_id", "") == kid, "Authority lookup failed");

            const Json data = {{"setting", "fixture-sensitive-value"}};
            Check(state.AccessValue(workload, kid, "app.setting", &data, status).value("stored", false), "Could not write KVS");
            Check(ReadBoundedFile(directory / "kvs.json", 8192).find("fixture-sensitive-value") == std::string::npos,
                "KVS wrote plaintext");
        }
        {
            WorkloadStore state(registry, rootKey);
            int status = 200;
            const auto reloaded = state.AccessValue(workload, kid, "app.setting", nullptr, status);
            Check(reloaded.at("value").value("setting", "") == "fixture-sensitive-value", "Native KVS did not reload");
            Check(state.Terminate(workload, lease) && state.Terminate(workload, lease), "Termination was not idempotent");
            (void)state.AccessValue(workload, kid, "app.setting", nullptr, status);
            Check(status == 403 && !state.Active(workload, kid), "Terminated lease still had access");
        }
        std::cout << "KeyForge workload state checks passed.\n";
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
