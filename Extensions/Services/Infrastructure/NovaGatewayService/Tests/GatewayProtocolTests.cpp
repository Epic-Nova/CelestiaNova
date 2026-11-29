#include "GatewayProtocol.h"

#include <atomic>
#include <chrono>
#include <fstream>
#include <iostream>
#include <thread>

namespace {

using Gateway::Json;
using namespace std::string_view_literals;

constexpr auto Shard = "infra.auth-api"sv;
constexpr auto OtherShard = "infra.other"sv;
const Json Configuration = {{"cpu_millicores", 500}, {"memory_bytes", 536870912}};

void Expect(bool condition, const char* message) {
    if (!condition) throw std::runtime_error(message);
}

template <typename Operation>
void FaultIs(Operation operation, int status, std::string_view code) {
    try {
        operation();
    } catch (const Gateway::Fault& fault) {
        Expect(fault.status == status && fault.code == code, "Unexpected gateway error code.");
        return;
    }
    throw std::runtime_error("Expected a gateway fault.");
}

Json Envelope(std::string_view operation, Json input, std::string_view shard = Shard) {
    return {{"version", 1}, {"schema_version", 1}, {"operation", operation}, {"shard_id", shard},
            {"input", std::move(input)}};
}

struct Scratch {
    Scratch() : path(std::filesystem::temp_directory_path() /
        ("celestia-gateway-test-" + std::to_string(std::chrono::steady_clock::now().time_since_epoch().count()))) {
        Expect(std::filesystem::create_directory(path), "Test state directory could not be created.");
    }
    ~Scratch() {
        std::error_code ignored;
        std::filesystem::remove_all(path, ignored);
    }
    const std::filesystem::path path;
};

void Run() {
    Scratch scratch;
    Gateway::StateStore state(scratch.path);
    const auto query = Envelope("workload.config.get", Json::object());
    const auto command = Envelope("workload.config.set", {{"expected_revision", 0}, {"configuration", Configuration}});
    std::atomic<int> calls = 0;
    const Gateway::WorkloadVerifier verifier = [&](std::string_view token, std::string_view shard, std::string_view capability) {
        ++calls;
        if (token == "unavailable") throw std::runtime_error("mock fault");
        return shard == Shard && (token == "writer" || (token == "reader" && capability == "gateway.config.read"));
    };
    const auto invoke = [&](std::string_view surface, const Json& body, std::string_view token = "writer") {
        return Gateway::ExecuteCall(surface, body, token, verifier, state);
    };

    const auto& registry = Gateway::MappingRegistry();
    Expect(registry.at("schema_version") == 1 && registry.at("operations").size() == 2, "Invalid catalog.");
    const auto& querySchema = registry.at("operations").at(0);
    const auto& commandSchema = registry.at("operations").at(1);
    Expect(Gateway::Conforms(query, querySchema.at("request_schema")), "Query does not match exported schema.");
    Expect(Gateway::Conforms(command, commandSchema.at("request_schema")), "Command does not match exported schema.");

    FaultIs([&] { invoke("command", query); }, 400, "wrong_operation_kind");
    FaultIs([&] { invoke("query", command); }, 400, "wrong_operation_kind");
    auto malformed = query;
    malformed["schema_version"] = 2;
    FaultIs([&] { invoke("query", malformed); }, 400, "unsupported_version");
    malformed = query;
    malformed["shard_id"] = "../foreign";
    FaultIs([&] { invoke("query", malformed); }, 400, "invalid_request");
    malformed = query;
    malformed["operation"] = "unregistered.operation";
    FaultIs([&] { invoke("query", malformed); }, 404, "unknown_operation");
    malformed = query;
    malformed["input"]["url"] = "https://unexpected.example";
    FaultIs([&] { invoke("query", malformed); }, 400, "invalid_request");
    Expect(calls == 0, "An invalid gateway request reached the verifier.");

    FaultIs([&] { invoke("command", command, "reader"); }, 403, "forbidden");
    malformed = query;
    malformed["shard_id"] = OtherShard;
    FaultIs([&] { invoke("query", malformed); }, 403, "forbidden");
    FaultIs([&] { invoke("command", command, "unavailable"); }, 503, "authority_unavailable");
    const auto empty = invoke("query", query, "reader");
    Expect(empty.at("data").at("revision") == 0 && empty.at("data").at("configuration").is_null(),
           "Unauthorized commands changed state.");
    Expect(Gateway::Conforms(empty, querySchema.at("response_schema")), "Empty result does not match exported schema.");

    auto different = command;
    different["input"]["configuration"]["cpu_millicores"] = 750;
    std::atomic<int> writes = 0;
    std::atomic<int> conflicts = 0;
    const auto compete = [&](const Json& input) {
        try {
            invoke("command", input);
            ++writes;
        } catch (const Gateway::Fault& fault) {
            if (fault.status == 409 && fault.details.at("current_revision") == 1) ++conflicts;
        }
    };
    std::thread first(compete, std::cref(command));
    std::thread second(compete, std::cref(different));
    first.join();
    second.join();
    Expect(writes == 1 && conflicts == 1, "Concurrent commands did not respect optimistic concurrency.");

    const auto stored = invoke("query", query).at("data");
    Gateway::StateStore restarted(scratch.path);
    Expect(restarted.Get(Shard) == stored, "Gateway restart lost the existing state.");
    Expect(restarted.Get(OtherShard).at("revision") == 0, "A Shard read another Shard's state.");
    auto idempotent = Envelope("workload.config.set", {{"expected_revision", 1}, {"configuration", stored.at("configuration")}});
    const auto unchanged = invoke("command", idempotent);
    Expect(unchanged.at("data") == stored && Gateway::Conforms(unchanged, commandSchema.at("response_schema")),
           "A repeated identical update changed the revision.");

    auto replacement = stored.at("configuration");
    replacement["cpu_millicores"] = 1000;
    Expect(restarted.Set(Shard, 1, replacement).at("revision") == 2, "Updating an existing persisted record failed.");
    std::filesystem::path record;
    for (const auto& entry : std::filesystem::directory_iterator(scratch.path)) {
        if (entry.path().extension() == ".json") record = entry.path();
    }
    const auto filename = record.filename().string();
    Expect(filename == "dae35704346ddd53af24d047dce0910a350f675ac6060c497b11544ebce30e39.json",
           "State filename differs from the SHA-256 address used by the previous runtime.");
    {
        std::ofstream damaged(record, std::ios::trunc);
        damaged << "{bad json";
    }
    FaultIs([&] { invoke("query", query); }, 503, "state_unavailable");
}

} // namespace

int main() {
    try {
        Run();
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
    return 0;
}
