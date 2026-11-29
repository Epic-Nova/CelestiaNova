#include "VerticalScalingPolicy.h"

#include <cstdlib>
#include <iostream>
#include <limits>
#include <string_view>

using namespace AstraScale;
using namespace std::chrono_literals;

namespace {

constexpr std::uint64_t MiB = 1024 * 1024;
const MeasurementTime Now = MeasurementTime{} + 100s;
const WorkloadResources Current{500, 512 * MiB};

void Expect(const VerticalScalingDecision& decision, VerticalScalingOutcome outcome,
            WorkloadResources expected, std::string_view description) {
    if (decision.outcome != outcome || decision.recommended.cpuMillicores != expected.cpuMillicores
        || decision.recommended.memoryBytes != expected.memoryBytes) {
        std::cerr << description << '\n';
        std::exit(EXIT_FAILURE);
    }
}

std::vector<WorkloadSample> Window(WorkloadResources usage) {
    return {{Now - 14s, usage}, {Now - 8s, usage}, {Now - 2s, usage}};
}

VerticalScalingPolicy ExamplePolicy() {
    VerticalScalingPolicy policy;
    policy.enabled = true;
    policy.cpuMillicores = {250, 750, 200};
    policy.memoryBytes = {256 * MiB, 768 * MiB, 256 * MiB};
    return policy;
}

void TestResourceDecisions() {
    const auto policy = ExamplePolicy();
    Expect(EvaluateVerticalScaling(policy, Current, Window({400, 100 * MiB}), Now),
           VerticalScalingOutcome::Increase, {700, 512 * MiB}, "Increase CPU without reducing memory.");
    Expect(EvaluateVerticalScaling(policy, Current, Window({150, 410 * MiB}), Now),
           VerticalScalingOutcome::Increase, {500, 768 * MiB}, "Increase memory without reducing CPU.");
    Expect(EvaluateVerticalScaling(policy, {700, 640 * MiB}, Window({660, 560 * MiB}), Now),
           VerticalScalingOutcome::Increase, {750, 768 * MiB}, "Clamp increases to configured ceilings.");
    Expect(EvaluateVerticalScaling(policy, {750, 768 * MiB}, Window({650, 720 * MiB}), Now),
           VerticalScalingOutcome::AtLimit, {750, 768 * MiB}, "Hold at ceilings during sustained pressure.");
    Expect(EvaluateVerticalScaling(policy, Current, Window({100, 128 * MiB}), Now),
           VerticalScalingOutcome::Decrease, {300, 256 * MiB}, "Reduce both resources when safely underused.");
    Expect(EvaluateVerticalScaling(policy, {300, 384 * MiB}, Window({75, 96 * MiB}), Now),
           VerticalScalingOutcome::Decrease, {250, 256 * MiB}, "Clamp reductions to configured floors.");

    auto aggressive = policy;
    aggressive.memoryBytes = {128 * MiB, 768 * MiB, 512 * MiB};
    Expect(EvaluateVerticalScaling(aggressive, Current, Window({300, 128 * MiB}), Now),
           VerticalScalingOutcome::Hold, Current, "Preserve headroom when a reduction would saturate memory.");
    auto spike = Window({100, 90 * MiB});
    spike.back().usage.cpuMillicores = 400;
    Expect(EvaluateVerticalScaling(policy, Current, spike, Now),
           VerticalScalingOutcome::Hold, Current, "Do not react to a single high sample.");
}

void TestInputsAndTiming() {
    const auto window = Window({450, 450 * MiB});
    auto policy = ExamplePolicy();
    policy.enabled = false;
    Expect(EvaluateVerticalScaling(policy, Current, window, Now),
           VerticalScalingOutcome::Disabled, Current, "Scaling requires explicit enablement.");

    policy.enabled = true;
    policy.scaleDownPercent = policy.scaleUpPercent;
    Expect(EvaluateVerticalScaling(policy, Current, window, Now),
           VerticalScalingOutcome::InvalidPolicy, Current, "Require ordered thresholds.");
    policy = ExamplePolicy();
    Expect(EvaluateVerticalScaling(policy, {0, Current.memoryBytes}, window, Now),
           VerticalScalingOutcome::InvalidCurrentLimits, {0, Current.memoryBytes}, "Reject an unlimited CPU budget.");
    Expect(EvaluateVerticalScaling(policy, Current, window, Now, Now - 20s),
           VerticalScalingOutcome::Cooldown, Current, "Wait after an applied resource change.");

    auto stale = window;
    stale.front().measuredAt = Now - 31s;
    Expect(EvaluateVerticalScaling(policy, Current, stale, Now),
           VerticalScalingOutcome::InsufficientFreshSamples, Current, "Ignore pressure based on stale telemetry.");
    auto repeated = window;
    repeated[1].measuredAt = repeated[0].measuredAt;
    Expect(EvaluateVerticalScaling(policy, Current, repeated, Now),
           VerticalScalingOutcome::InsufficientFreshSamples, Current, "Require distinct ordered sample times.");
    auto future = window;
    future.back().measuredAt = Now + 1s;
    Expect(EvaluateVerticalScaling(policy, Current, future, Now),
           VerticalScalingOutcome::InsufficientFreshSamples, Current, "Reject a future timestamp.");
    Expect(EvaluateVerticalScaling(policy, Current, {window.back()}, Now),
           VerticalScalingOutcome::InsufficientFreshSamples, Current, "Require a full observation window.");
    policy.cooldown = 1s;
    Expect(EvaluateVerticalScaling(policy, Current, window, Now, Now - 10s),
           VerticalScalingOutcome::InsufficientFreshSamples, Current, "Use samples collected under the current limits.");
}

void TestLargeAllocations() {
    auto policy = ExamplePolicy();
    const auto largest = std::numeric_limits<std::uint64_t>::max();
    policy.memoryBytes = {1, largest, largest};
    const WorkloadResources allocation{500, largest - 1};
    Expect(EvaluateVerticalScaling(policy, allocation, Window({300, largest - 1}), Now),
           VerticalScalingOutcome::Increase, {500, largest}, "Do not overflow percentage or step calculations.");
}

} // namespace

int main() {
    TestResourceDecisions();
    TestInputsAndTiming();
    TestLargeAllocations();
}
