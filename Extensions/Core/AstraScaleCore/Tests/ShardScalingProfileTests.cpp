#include "ShardScalingProfile.h"

#include <cstdlib>
#include <iostream>

#ifndef _WIN32
#include <filesystem>
#include <fstream>
#include <sys/stat.h>
#include <unistd.h>
#endif

namespace {

const std::string ContainerId(64, '0');
constexpr std::string_view Shard = "workload:fixture";

void Expect(bool ok, const char* description) {
    if (!ok) {
        std::cerr << description << '\n';
        std::exit(1);
    }
}

void TestPolicy() {
    using namespace AstraScale;
    constexpr std::string_view profile = R"({
      "shard_id":"workload:fixture","vpn_memberships":[],
      "scaling":{"enabled":true,"cpu_millicores":{"minimum":500,"maximum":1000,"step":100},
        "memory_bytes":{"minimum":67108864,"maximum":268435456,"step":67108864},
        "scale_up_percent":75,"consecutive_samples":2,"cooldown_seconds":31},
      "bootstrap":{}
    })";
    const auto policy = DecodeShardScalingProfile(profile, Shard);
    Expect(policy && policy->enabled && policy->scaleUpPercent == 75 && policy->scaleDownPercent == 30 &&
        policy->cpuMillicores.minimum == 500 && policy->memoryBytes.maximum == 268435456 &&
        policy->consecutiveSamples == 2 && policy->cooldown.count() == 31, "Read the typed Shard policy.");
    Expect(!DecodeShardScalingProfile(profile, "other-shard"), "Reject profile for a different Shard.");
    const auto disabled = DecodeShardScalingProfile(R"({"shard_id":"workload:fixture","scaling":{}})", Shard);
    Expect(disabled && !disabled->enabled, "An empty Auth scaling object opts out.");
    const auto horizontalOnly = DecodeShardScalingProfile(
        R"({"shard_id":"workload:fixture","scaling":{"min_replicas":1,"max_replicas":2}})", Shard);
    Expect(horizontalOnly && !horizontalOnly->enabled, "A horizontal-only Auth profile opts out of vertical advice.");
    const auto nestedHorizontal = DecodeShardScalingProfile(
        R"({"shard_id":"workload:fixture","scaling":{"horizontal":{"enabled":true,"min_replicas":1,"max_replicas":3,
          "scale_up_percent":70,"scale_down_percent":25,"cooldown_seconds":60}}})", Shard);
    Expect(nestedHorizontal && !nestedHorizontal->enabled, "A service replica policy leaves vertical advice disabled.");
    Expect(!DecodeShardScalingProfile(
        R"({"shard_id":"workload:fixture","scaling":{"scale_up_percent":75}})", Shard),
        "Vertical policy options require an explicit enabled flag.");
    const std::string longestShard(255, 'a');
    Expect(DecodeShardScalingProfile("{\"shard_id\":\"" + longestShard + "\",\"scaling\":{}}", longestShard).has_value(),
        "Accept the Auth workload Shard limit.");
    Expect(!IsShardId(longestShard + 'a'), "Reject a Shard ID over the Auth workload limit.");
    Expect(!DecodeShardScalingProfile(
        R"({"shard_id":"workload:fixture","scaling":{"enabled":true,"cpu_millicores":{"minimum":1}}})", Shard),
        "Enabled scaling requires complete resource limits.");
    Expect(!DecodeShardScalingProfile(
        R"({"shard_id":"foreign","shard_id":"workload:fixture","scaling":{}})", Shard),
        "Reject ambiguous repeated keys.");
    Expect(!DecodeShardScalingProfile(
        R"({"shard_id":"workload:fixture","scaling":{},"ignored":[[[[[[[[[0]]]]]]]]]})", Shard),
        "Reject overdeep JSON even in unrelated fields.");
}

#ifndef _WIN32
void TestLocalHandoff() {
    using namespace AstraScale;
    char directoryName[] = "/tmp/astrascale-profile.XXXXXX";
    const auto* directory = mkdtemp(directoryName);
    Expect(directory, "Create private profile fixture directory.");
    struct FixtureDirectory {
        std::filesystem::path path;
        ~FixtureDirectory() {
            std::error_code error;
            std::filesystem::remove_all(path, error);
        }
    } fixture{directory};

    const auto path = fixture.path / "profile.json";
    {
        std::ofstream profile(path, std::ios::binary);
        profile << R"({"shard_id":"workload:fixture","scaling":{}})";
        Expect(profile.good(), "Write profile fixture.");
    }
    Expect(chmod(path.c_str(), 0600) == 0, "Restrict writes to the profile owner.");
    const auto valid = ReadLocalShardScalingProfile(path.c_str(), Shard);
    Expect(valid && !valid->enabled, "Read and validate the protected local profile.");
    Expect(!ReadLocalShardScalingProfile(path.c_str(), "another-shard"), "Reject a local profile for a different Shard.");
    Expect(!ReadLocalShardScalingProfile("profile.json", Shard), "Require an absolute handoff path.");

    const auto redirect = fixture.path / "redirect.json";
    Expect(symlink(path.c_str(), redirect.c_str()) == 0, "Create a symlink fixture.");
    Expect(!ReadLocalShardScalingProfile(redirect.c_str(), Shard), "Reject symlink handoffs.");
    const auto pipe = fixture.path / "pipe.json";
    Expect(mkfifo(pipe.c_str(), 0600) == 0, "Create a FIFO fixture.");
    Expect(!ReadLocalShardScalingProfile(pipe.c_str(), Shard), "Reject non-regular files without blocking.");
    Expect(chmod(path.c_str(), 0660) == 0, "Make the fixture writable by its group.");
    Expect(!ReadLocalShardScalingProfile(path.c_str(), Shard), "Reject group-writable profiles.");
    Expect(chmod(path.c_str(), 0600) == 0, "Restore private permissions.");
    std::filesystem::resize_file(path, MaximumProfileBytes + 1);
    Expect(!ReadLocalShardScalingProfile(path.c_str(), Shard), "Reject oversized profiles.");
}
#endif

void TestTelemetry() {
    using namespace AstraScale;
    const auto inspection = "{\"id\":\"" + ContainerId + R"(","running":true,"started_at":"fixture",
      "nano_cpus":500000000,"memory":134217728,"cpu_quota":0,"cpu_period":0,"cpuset_cpus":"",
      "shard_id":"workload:fixture"})";
    const auto container = DecodeContainerObservation(inspection, ContainerId, Shard);
    Expect(container && container->limits.cpuMillicores == 500 && container->limits.memoryBytes == 134217728,
        "Read matching explicit Docker limits.");
    Expect(!DecodeContainerObservation(inspection, ContainerId, "foreign"),
        "Reject Docker container that belongs to another Shard.");
    Expect(!DecodeContainerObservation(inspection, "short-id", Shard), "Require the full container ID.");

    const auto stats = "{\"id\":\"" + ContainerId + R"(",
      "cpu_stats":{"cpu_usage":{"total_usage":200},"online_cpus":4,"system_cpu_usage":2000},
      "precpu_stats":{"cpu_usage":{"total_usage":100},"system_cpu_usage":1000},
      "memory_stats":{"usage":30123456,"limit":134217728}})";
    const auto usage = DecodeContainerUsage(stats, ContainerId, container->limits);
    Expect(usage && usage->cpuMillicores == 400 && usage->memoryBytes == 30123456,
        "Compute CPU millicores and read total memory usage.");
    Expect(!DecodeContainerUsage(stats, ContainerId, {500, 461217728}), "Reject a changed memory limit.");
    Expect(!DecodeContainerUsage(R"({"cpu_stats":null})", ContainerId, container->limits),
        "Missing telemetry never becomes a zero-use sample.");
}

} // namespace

int main() {
    TestPolicy();
    TestTelemetry();
#ifndef _WIN32
    TestLocalHandoff();
#endif
}
