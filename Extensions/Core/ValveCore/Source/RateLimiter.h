#pragma once

#include "ExtensionSpecific/IValvePolicyProvider.h"

#include <chrono>
#include <cstddef>
#include <cstdint>
#include <list>
#include <map>
#include <mutex>
#include <string>
#include <vector>

namespace ValveCore {

enum class Algorithm { TokenBucket, LeakyBucket };
enum class LimiterState { Stopped, InvalidConfiguration, Ready };

inline constexpr std::size_t MaxPolicies = 32;
inline constexpr std::size_t MaxTrackedKeys = 32'768;
inline constexpr std::int64_t MaxRequestCount = 1'000'000;
inline constexpr std::int64_t MaxIntervalMillis = 86'400'000;

struct RatePolicy {
    std::string name;
    Algorithm algorithm = Algorithm::TokenBucket;
    std::int64_t capacity = 0;
    std::int64_t requestsPerInterval = 0;
    std::int64_t intervalMillis = 0;
    std::size_t maxKeys = 0;
};

struct RateLimiterSnapshot {
    LimiterState state = LimiterState::Stopped;
    std::size_t policies = 0;
    std::size_t keys = 0;
    std::uint64_t admitted = 0;
    std::uint64_t denied = 0;
};

class RateLimiter {
public:
    using TimePoint = std::chrono::time_point<std::chrono::steady_clock, std::chrono::milliseconds>;

    bool Configure(const std::vector<RatePolicy>& policies);
    void Stop();
    Core::ValveLimitStatus Check(const std::string& policyName, const std::string& key, TimePoint now);
    std::vector<std::string> ListPolicies() const;
    std::vector<RatePolicy> ActiveRules() const;
    RateLimiterSnapshot Snapshot() const;

private:
    struct Bucket {
        std::int64_t level;
        TimePoint lastTouched;
        std::list<std::string>::iterator position;
    };

    struct PolicyState {
        RatePolicy config;
        std::list<std::string> leastRecentlyTouched;
        std::map<std::string, Bucket, std::less<>> buckets;
    };

    Core::ValveLimitStatus Deny(const std::string& policyName, const char* reason,
                                std::int64_t retryAfterMillis = 0);

    mutable std::mutex mutex_;
    std::map<std::string, PolicyState, std::less<>> policies_;
    LimiterState state_ = LimiterState::Stopped;
    TimePoint lastObserved_ = TimePoint::min();
    std::uint64_t admitted_ = 0;
    std::uint64_t denied_ = 0;
};

} // namespace ValveCore
