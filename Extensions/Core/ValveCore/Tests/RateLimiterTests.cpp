#include "PolicyConfig.h"
#include "RateLimiter.h"

#include <atomic>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <thread>
#include <vector>

using ValveCore::Algorithm;
using ValveCore::LimiterState;
using ValveCore::RateLimiter;
using ValveCore::RatePolicy;

namespace {

void Require(bool condition, const char* message) {
    if (condition) return;
    std::cerr << message << '\n';
    std::exit(EXIT_FAILURE);
}

RateLimiter::TimePoint At(std::int64_t milliseconds) {
    return RateLimiter::TimePoint(std::chrono::milliseconds(milliseconds));
}

void CheckMeter(Algorithm algorithm) {
    RateLimiter limiter;
    Require(limiter.Configure({{"requests", algorithm, 3, 2, 3'000, 16},
                               {"other", algorithm, 1, 1, 500, 2}}), "policies must configure");
    Require(limiter.ListPolicies() == std::vector<std::string>{"other", "requests"}, "list only configured policies");

    for (const auto remaining : {2, 1, 0}) {
        const auto decision = limiter.Check("requests", "client", At(0));
        Require(decision.Allowed && decision.RemainingRequests == remaining && decision.ResetTimeSeconds == 0,
                "an admitted request consumes exactly one token or slot");
    }
    auto denied = limiter.Check("requests", "client", At(0));
    Require(!denied.Allowed && denied.RemainingRequests == 0 && denied.ResetTimeSeconds == 2
                && denied.PolicyName == "requests" && denied.Reason == "rate-limited",
            "exhaustion must include a rounded-up relative retry delay");
    Require(!limiter.Check("requests", "client", At(999)).Allowed, "a partial refill is insufficient");
    denied = limiter.Check("requests", "client", At(1'499));
    Require(!denied.Allowed && denied.ResetTimeSeconds == 1, "carry sub-request credit through denied probes");
    Require(limiter.Check("requests", "client", At(1'500)).Allowed, "recover exactly at the refill boundary");
    Require(limiter.Check("requests", "other-client", At(1'500)).RemainingRequests == 2, "clients are isolated");
    Require(limiter.Check("other", "client", At(1'500)).Allowed, "policies are isolated");
    Require(!limiter.Check("requests", "client", At(100)).Allowed, "a delayed timestamp cannot grant another admission");

    const auto snapshot = limiter.Snapshot();
    Require(snapshot.state == LimiterState::Ready && snapshot.policies == 2 && snapshot.keys == 3
                && snapshot.admitted == 6 && snapshot.denied == 4,
            "status reports aggregate counts after admissions and denials");
}

void CheckBoundedKeys() {
    RateLimiter limiter;
    Require(limiter.Configure({{"api", Algorithm::TokenBucket, 1, 1, 1'000, 2}}), "bounded policy must configure");
    Require(limiter.Check("api", "oldest", At(0)).Allowed, "admit first key");
    Require(limiter.Check("api", "newer", At(10)).Allowed, "admit second key");
    const auto overflow = limiter.Check("api", "another", At(20));
    Require(!overflow.Allowed && overflow.Reason == "key-capacity-exhausted" && overflow.ResetTimeSeconds == 1,
            "deny new keys at capacity while the oldest key has consumed credit");
    Require(!limiter.Check("api", "oldest", At(999)).Allowed, "an existing key retains its exhausted state");
    Require(!limiter.Check("api", "another", At(1'000)).Allowed, "a recently touched key is not evicted prematurely");
    Require(limiter.Check("api", "another", At(1'010)).Allowed, "evict only the fully recovered idle key");
    Require(limiter.Snapshot().keys == 2, "the configured key bound is enforced");
}

void CheckConfiguration(const nlohmann::json& descriptor) {
    RateLimiter limiter;
    Require(!limiter.Check("default-api-limit", "client", At(0)).Allowed, "stopped limiter denies");
    Require(limiter.Configure(ValveCore::ReadPolicies(descriptor)), "shipping descriptor configures");
    Require(limiter.Check("default-api-limit", "client", At(0)).Allowed, "shipping policy grants available budget");
    Require(limiter.Check("does-not-exist", "client", At(0)).Reason == "unknown-policy", "unknown policy fails closed");
    Require(limiter.Check("bad name", "client", At(0)).Reason == "invalid-policy-name", "validate policy identifiers");
    Require(limiter.Check("default-api-limit", "", At(0)).Reason == "invalid-key", "empty key fails closed");
    Require(limiter.Check("default-api-limit", std::string(513, 'x'), At(0)).Reason == "invalid-key", "oversized key fails closed");

    for (const auto& mutation : std::vector<nlohmann::json>{
             {{"algorithm", "random"}}, {{"maxKeys", -1}}, {{"capacity", 0}},
             {{"requestsPerInterval", 1.0}}, {{"intervalMillis", UINT64_MAX}}, {{"unexpected", true}}}) {
        auto invalid = descriptor;
        invalid["optional"]["rateLimitPolicies"][0].update(mutation);
        Require(!limiter.Configure(ValveCore::ReadPolicies(invalid)), "reject invalid or unknown policy metadata");
        Require(limiter.Snapshot().state == LimiterState::InvalidConfiguration && limiter.ListPolicies().empty(),
                "an invalid configuration cannot retain a prior allow policy");
        Require(!limiter.Check("default-api-limit", "client", At(0)).Allowed, "invalid configuration denies");
    }
    const RatePolicy policy{"api", Algorithm::TokenBucket, 1, 1, 1, ValveCore::MaxTrackedKeys};
    auto second = policy;
    second.name = "second";
    Require(!limiter.Configure({policy, policy}), "reject duplicate policies");
    Require(!limiter.Configure({policy, second}), "bound aggregate keys across policies");
    Require(limiter.Configure({policy}), "recover after an invalid configuration");
    limiter.Stop();
    Require(limiter.Snapshot().state == LimiterState::Stopped && limiter.Snapshot().keys == 0, "shutdown releases buckets");
}

void CheckClockExtremes() {
    RateLimiter limiter;
    Require(limiter.Configure({{"api", Algorithm::LeakyBucket, 10, 1, 1'000, 1}}), "clock-extreme policy configures");
    Require(limiter.Check("api", "first", RateLimiter::TimePoint::min()).Allowed, "admit at minimum clock value");
    Require(limiter.Check("api", "second", RateLimiter::TimePoint::max()).RemainingRequests == 9,
            "discard elapsed time beyond recovery before doing duration arithmetic");
}

void CheckConcurrentAdmission() {
    RateLimiter limiter;
    Require(limiter.Configure({{"api", Algorithm::TokenBucket, 25, 1, 1'000, 1}}), "concurrent policy configures");
    std::atomic<unsigned> admitted{0};
    std::vector<std::thread> workers;
    for (int worker = 0; worker < 8; ++worker) {
        workers.emplace_back([&] {
            for (int request = 0; request < 100; ++request) {
                if (limiter.Check("api", "same-client", At(0)).Allowed) ++admitted;
            }
        });
    }
    for (auto& worker : workers) worker.join();
    Require(admitted == 25 && limiter.Snapshot().denied == 775, "concurrent calls cannot overspend the bucket");
}

} // namespace

int main(int argc, char** argv) {
    Require(argc == 2, "supply the shipping ValveCore descriptor path");
    std::ifstream descriptorFile(argv[1]);
    Require(static_cast<bool>(descriptorFile), "open shipping ValveCore descriptor");
    const auto descriptor = nlohmann::json::parse(descriptorFile);
    CheckMeter(Algorithm::TokenBucket);
    CheckMeter(Algorithm::LeakyBucket);
    CheckBoundedKeys();
    CheckConfiguration(descriptor);
    CheckClockExtremes();
    CheckConcurrentAdmission();
}
