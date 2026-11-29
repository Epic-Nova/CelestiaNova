#include "AstraScaleCore.h"

#include "Core/ExtensionRegistry.h"
#include "Core/ProgressTracker.h"
#include "ShardScalingProfile.h"
#include "TerminalAgent.h"
#include "json.hpp"

#include <cstdlib>
#include <iostream>
#include <utility>

namespace {
constexpr auto ExtensionId = "astrascalecore";

void Report(const std::string& phase, int percent, bool active, bool failed = false) {
    Core::ProgressTracker::Publish({"vertical-scaling", ExtensionId, phase, percent, active, failed});
}

#ifndef _WIN32

const char* Environment(const char* key) {
    const auto* value = std::getenv(key);
    return value ? value : "";
}

std::optional<std::string> RunLocal(CoreTerminal::ITerminalAgent& terminal, std::string command,
                                   std::size_t maximumBytes) {
    CoreTerminal::TerminalCommandRequest request;
    request.command = std::move(command);
    auto result = terminal.ExecuteCommandSync(request);
    if (result.exitCode != 0 || result.stdOut.size() > maximumBytes) {
        return std::nullopt;
    }
    return std::move(result.stdOut);
}

std::optional<AstraScale::ObservedContainer> InspectContainer(
    CoreTerminal::ITerminalAgent& terminal, const std::string& id, std::string_view shard) {
    if (!AstraScale::IsContainerId(id)) {
        return std::nullopt;
    }
    // Docker's full inspect document includes application environment values.
    // Request only the limit, generation and Shard fields used by the preview.
    constexpr const char* command =
        "timeout 6s docker --host unix:///var/run/docker.sock container inspect --format "
        "'{\"id\":{{json .Id}},\"running\":{{json .State.Running}},\"started_at\":{{json .State.StartedAt}},"
        "\"nano_cpus\":{{json .HostConfig.NanoCpus}},\"memory\":{{json .HostConfig.Memory}},"
        "\"cpu_quota\":{{json .HostConfig.CpuQuota}},\"cpu_period\":{{json .HostConfig.CpuPeriod}},"
        "\"cpuset_cpus\":{{json .HostConfig.CpusetCpus}},"
        "\"shard_id\":{{json (index .Config.Labels \"com.epicnova.celestia.shard\")}}}' ";
    const auto output = RunLocal(terminal, command + id, AstraScale::MaximumProfileBytes);
    return output ? AstraScale::DecodeContainerObservation(*output, id, shard) : std::nullopt;
}

std::optional<AstraScale::WorkloadResources> ObserveUsage(
    CoreTerminal::ITerminalAgent& terminal, const std::string& id, AstraScale::WorkloadResources limits) {
    if (!AstraScale::IsContainerId(id)) {
        return std::nullopt;
    }
    constexpr const char* command =
        "curl --disable --silent --fail --max-time 5 --max-filesize 65536 --noproxy '*' "
        "--unix-socket /var/run/docker.sock 'http://localhost/containers/";
    const auto output = RunLocal(terminal, command + id + "/stats?stream=false'", AstraScale::MaximumStatsBytes);
    return output ? AstraScale::DecodeContainerUsage(*output, id, limits) : std::nullopt;
}

struct Preview {
    AstraScale::WorkloadResources current;
    AstraScale::VerticalScalingDecision decision;
};

std::optional<Preview> PreviewContainer(const AstraScale::VerticalScalingPolicy& policy, const std::string& id,
                                        std::string_view shard) {
    using namespace AstraScale;
    auto* terminal = dynamic_cast<CoreTerminal::ITerminalAgent*>(
        Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("terminalagent"));
    if (!terminal) {
        return std::nullopt;
    }
    const auto before = InspectContainer(*terminal, id, shard);
    if (!before) {
        return std::nullopt;
    }
    const auto initial = EvaluateVerticalScaling(policy, before->limits, {}, std::chrono::steady_clock::now());
    if (initial.outcome != VerticalScalingOutcome::InsufficientFreshSamples) {
        return Preview{before->limits, initial};
    }
    Report("Sampling the local Shard container.", 30, true);
    std::vector<WorkloadSample> samples;
    samples.reserve(policy.consecutiveSamples);
    for (std::size_t count = 0; count < policy.consecutiveSamples; ++count) {
        const auto usage = ObserveUsage(*terminal, id, before->limits);
        if (!usage) {
            return std::nullopt;
        }
        samples.push_back({std::chrono::steady_clock::now(), *usage});
    }
    const auto after = InspectContainer(*terminal, id, shard);
    if (!after || before->startedAt != after->startedAt || before->limits.cpuMillicores != after->limits.cpuMillicores ||
        before->limits.memoryBytes != after->limits.memoryBytes) {
        return std::nullopt;
    }
    return Preview{before->limits, EvaluateVerticalScaling(policy, before->limits, samples, std::chrono::steady_clock::now())};
}

void PrintPreview(const Preview& preview) {
    const auto resources = [](AstraScale::WorkloadResources values) {
        return nlohmann::json{{"cpu_millicores", values.cpuMillicores}, {"memory_bytes", values.memoryBytes}};
    };
    std::cout << nlohmann::json{{"outcome", AstraScale::OutcomeName(preview.decision.outcome)},
        {"current", resources(preview.current)}, {"recommended", resources(preview.decision.recommended)}}.dump() << '\n';
}

#endif
} // namespace

std::vector<Core::FExtensionCliArgDescriptor> AstraScaleCoreModule::GetCliArgDescriptors() const {
    return {
        {"astrascale-validate-profile", "Validate the local Shard profile against its expected Shard identifier.", true},
        {"astrascale-preview", "Measure a local Docker workload by full container ID and preview vertical scaling.", true}
    };
}

void AstraScaleCoreModule::ApplyCliArgs(const std::vector<Core::FExtensionCliArg>& args) {
    for (const auto& arg : args) {
        const bool validate = arg.Flag == "astrascale-validate-profile";
        if (!validate && arg.Flag != "astrascale-preview") {
            continue;
        }
#ifdef _WIN32
        Report("AstraScale profile validation and telemetry preview use a Linux container host.", 100, false, true);
#else
        const std::string_view expectedShard = validate ? std::string_view(arg.Value) :
            std::string_view(Environment("ASTRASCALE_SHARD_ID"));
        try {
            const auto policy = AstraScale::ReadLocalShardScalingProfile(Environment("ASTRASCALE_PROFILE_FILE"), expectedShard);
            if (!policy) {
                if (!validate) {
                    SavePreviewHealth("degraded", "Vertical scaling preview unavailable: Shard profile rejected.");
                }
                Report("Shard scaling profile rejected. Verify the local profile and its Shard identifier.", 100, false, true);
                continue;
            }
            if (validate) {
                Report(policy->enabled ? "Shard vertical scaling policy is valid." : "Shard vertical scaling is disabled.",
                    100, false);
                continue;
            }
            if (!AstraScale::IsContainerId(arg.Value)) {
                Report("Supply the full lowercase hexadecimal Docker container ID.", 100, false, true);
                continue;
            }
            const auto preview = PreviewContainer(*policy, arg.Value, expectedShard);
            if (!preview) {
                SavePreviewHealth("degraded", "The local Shard workload could not be observed.");
                Report("Could not measure a stable local workload matching this Shard and its resource limits.", 100, false, true);
                continue;
            }
            const auto outcome = preview->decision.outcome;
            const auto summary = std::string("Vertical scaling preview: ") + AstraScale::OutcomeName(outcome);
            const bool unready = outcome == AstraScale::VerticalScalingOutcome::InvalidCurrentLimits ||
                outcome == AstraScale::VerticalScalingOutcome::InsufficientFreshSamples;
            PrintPreview(*preview);
            SavePreviewHealth(unready ? "degraded" : "healthy", summary + ".");
            Report(summary, 100, false, unready);
        } catch (...) {
            const char* summary = validate ? "Shard scaling profile could not be checked."
                                           : "Vertical scaling preview could not be evaluated.";
            if (!validate) {
                SavePreviewHealth("degraded", summary);
            }
            Report(summary, 100, false, true);
        }
#endif
    }
}
