#include "../Source/MeshRegistrySnapshot.h"

#include <json.hpp>

#include <chrono>
#include <iostream>
#include <stdexcept>

namespace {

using Json = nlohmann::json;

void Require(bool condition, const char* message) {
    if (!condition) throw std::runtime_error(message);
}

Json Registration(const std::string& id, const std::string& health, const std::string& expiry) {
    return {{"instance_id", id}, {"health", health}, {"expires_at", expiry},
        {"mesh_endpoint", "https://internal.invalid:8090"}, {"capabilities", {"status.snapshot"}}};
}

} // namespace

int main() {
    using MeshCore::ParseMeshRegistrySnapshot;
    using std::chrono::duration_cast;
    using std::chrono::seconds;

    const Json valid = {
        {"instances", Json::array({Registration("secondary", "degraded", "2025-01-01T00:00:00+00:00"),
            Registration("celestia.local-1", "healthy", "2025-01-01T00:00:00Z")})},
        {"policy", {{"minimum_quorum", 1}, {"criteria", {"operator_priority", "health", "capabilities", "uptime", "instance_id"}}}}
    };
    const auto snapshot = ParseMeshRegistrySnapshot(valid.dump());
    Require(snapshot && snapshot->leases.size() == 2, "Read the Auth API election response.");
    Require(snapshot->leases[0].instanceId == "celestia.local-1" && snapshot->leases[1].health == "degraded",
        "Keep only validated instance details in stable identifier order.");
    Require(snapshot->leases[0].expiresAt == snapshot->leases[1].expiresAt &&
        duration_cast<seconds>(snapshot->leases[0].expiresAt.time_since_epoch()).count() == 1735689600,
        "Normalize both UTC lease formats.");

    auto invalid = valid;
    invalid["instances"][1]["instance_id"] = "secondary";
    Require(!ParseMeshRegistrySnapshot(invalid.dump()), "Reject duplicate registrations.");
    invalid["instances"][1]["instance_id"] = "node\x1b[2J";
    Require(!ParseMeshRegistrySnapshot(invalid.dump()), "Reject an unsafe display identifier.");
    invalid = valid;
    invalid["instances"][0]["health"] = "reachable";
    Require(!ParseMeshRegistrySnapshot(invalid.dump()), "Reject undeclared health values.");
    invalid = valid;
    invalid["instances"][0]["expires_at"] = "2025-02-30T03:00:00Z";
    Require(!ParseMeshRegistrySnapshot(invalid.dump()), "Reject normalized invalid dates.");
    invalid["instances"][0]["expires_at"] = "2025-01-01T00:00:00+01:00";
    Require(!ParseMeshRegistrySnapshot(invalid.dump()), "Reject an unsupported timestamp zone.");
    invalid["instances"][0]["expires_at"] = 1735689600;
    Require(!ParseMeshRegistrySnapshot(invalid.dump()), "Reject an untyped expiry.");
    invalid.erase("policy");
    Require(!ParseMeshRegistrySnapshot(invalid.dump()), "Require a registry policy object.");
    Require(!ParseMeshRegistrySnapshot("{\"instances\":[],\"policy\":" + std::string(30, '[') + "0" + std::string(30, ']') + "}"),
        "Reject deeply nested JSON.");
    Require(!ParseMeshRegistrySnapshot(std::string(MeshCore::MaxMeshRegistryResponseBytes + 1, ' ')),
        "Reject an oversized response.");
    const auto election = MeshCore::ParseMeshHeartbeatElection(
        R"({"election":{"term":5,"candidate":"mesh-a","primary":"mesh-a","expires_at":1900000000}})");
    Require(election && election->primary == "mesh-a" && election->term == 5, "Read the elected primary lease.");
    Require(!MeshCore::ParseMeshHeartbeatElection(
        R"({"election":{"term":5,"candidate":"mesh-a","primary":"mesh-b","expires_at":1900000000}})"),
        "Reject a leader that does not match its candidate.");

    const auto empty = ParseMeshRegistrySnapshot(R"({"instances":[],"policy":{}})");
    Require(empty && empty->leases.empty(), "Accept a registry with no active registrations.");

    std::cout << "Mesh registry snapshot checks passed.\n";
}
