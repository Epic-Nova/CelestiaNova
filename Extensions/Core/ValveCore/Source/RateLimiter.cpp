#include "RateLimiter.h"

#include <algorithm>
#include <iterator>
#include <utility>

namespace ValveCore {
namespace {

constexpr std::size_t MaxKeyLength = 512;

bool ValidPolicyName(const std::string& name) {
    return !name.empty() && name.size() <= 64 && std::all_of(name.begin(), name.end(), [](const char character) {
        return (character >= 'a' && character <= 'z') || (character >= 'A' && character <= 'Z')
            || (character >= '0' && character <= '9') || character == '-' || character == '_' || character == '.';
    });
}

bool ValidPolicy(const RatePolicy& policy) {
    return ValidPolicyName(policy.name)
        && (policy.algorithm == Algorithm::TokenBucket || policy.algorithm == Algorithm::LeakyBucket)
        && policy.capacity > 0 && policy.capacity <= MaxRequestCount
        && policy.requestsPerInterval > 0 && policy.requestsPerInterval <= MaxRequestCount
        && policy.intervalMillis > 0 && policy.intervalMillis <= MaxIntervalMillis
        && policy.maxKeys > 0 && policy.maxKeys <= MaxTrackedKeys;
}

std::int64_t DivideRoundedUp(const std::int64_t numerator, const std::int64_t denominator) {
    return numerator / denominator + (numerator % denominator != 0);
}

std::int64_t ElapsedMillis(RateLimiter::TimePoint earlier, RateLimiter::TimePoint now, std::int64_t bound) {
    const auto maximum = std::chrono::milliseconds(bound);
    if (earlier <= RateLimiter::TimePoint::max() - maximum && now >= earlier + maximum) {
        return bound;
    }
    return (now - earlier).count();
}

} // namespace

bool RateLimiter::Configure(const std::vector<RatePolicy>& policies) {
    std::map<std::string, PolicyState, std::less<>> next;
    bool valid = !policies.empty() && policies.size() <= MaxPolicies;
    std::size_t totalKeys = 0;
    for (const auto& config : policies) {
        if (!valid || !ValidPolicy(config) || config.maxKeys > MaxTrackedKeys - totalKeys
            || !next.try_emplace(config.name, PolicyState{config, {}, {}}).second) {
            valid = false;
            break;
        }
        totalKeys += config.maxKeys;
    }

    if (!valid) next.clear();
    std::lock_guard<std::mutex> lock(mutex_);
    policies_.swap(next);
    state_ = valid ? LimiterState::Ready : LimiterState::InvalidConfiguration;
    lastObserved_ = TimePoint::min();
    admitted_ = 0;
    denied_ = 0;
    return valid;
}

void RateLimiter::Stop() {
    std::lock_guard<std::mutex> lock(mutex_);
    policies_.clear();
    state_ = LimiterState::Stopped;
}

Core::ValveLimitStatus RateLimiter::Deny(const std::string& policy, const char* reason,
                                         const std::int64_t retryAfterMillis) {
    ++denied_;
    return {false, 0, DivideRoundedUp(retryAfterMillis, 1'000), policy, reason};
}

Core::ValveLimitStatus RateLimiter::Check(const std::string& policyName, const std::string& key, TimePoint now) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (!ValidPolicyName(policyName)) return Deny({}, "invalid-policy-name");
    if (state_ != LimiterState::Ready) return Deny(policyName, "policy-unavailable");
    const auto policy = policies_.find(policyName);
    if (policy == policies_.end()) return Deny(policyName, "unknown-policy");
    if (key.empty() || key.size() > MaxKeyLength) return Deny(policyName, "invalid-key");

    now = std::max(now, lastObserved_);
    lastObserved_ = now;
    auto& state = policy->second;
    const auto& config = state.config;
    const std::int64_t unitsPerRequest = config.intervalMillis;
    const std::int64_t maxLevel = config.capacity * unitsPerRequest;
    const bool tokenBucket = config.algorithm == Algorithm::TokenBucket;
    auto entry = state.buckets.find(key);
    if (entry == state.buckets.end()) {
        if (state.buckets.size() == config.maxKeys) {
            const auto oldest = state.buckets.find(state.leastRecentlyTouched.front());
            const auto recoverMillis = DivideRoundedUp(maxLevel, config.requestsPerInterval);
            const auto idle = ElapsedMillis(oldest->second.lastTouched, now, recoverMillis);
            if (idle < recoverMillis) return Deny(policyName, "key-capacity-exhausted", recoverMillis - idle);
            state.buckets.erase(oldest);
            state.leastRecentlyTouched.pop_front();
        }
        state.leastRecentlyTouched.push_back(key);
        try {
            entry = state.buckets.emplace(key, Bucket{tokenBucket ? maxLevel : 0, now,
                                                     std::prev(state.leastRecentlyTouched.end())}).first;
        } catch (...) {
            state.leastRecentlyTouched.pop_back();
            throw;
        }
    } else {
        state.leastRecentlyTouched.splice(state.leastRecentlyTouched.end(), state.leastRecentlyTouched,
                                         entry->second.position);
    }

    // Integer units preserve sub-request refill credit across calls. The leaky
    // bucket is an admission meter: it drains backlog without queuing requests.
    auto& bucket = entry->second;
    const auto unitsToRecover = tokenBucket ? maxLevel - bucket.level : bucket.level;
    const auto recoverMillis = DivideRoundedUp(unitsToRecover, config.requestsPerInterval);
    const auto elapsed = ElapsedMillis(bucket.lastTouched, now, recoverMillis);
    const auto recovered = elapsed == recoverMillis ? unitsToRecover : elapsed * config.requestsPerInterval;
    bucket.lastTouched = now;
    bucket.level += tokenBucket ? recovered : -recovered;
    const auto available = tokenBucket ? bucket.level : maxLevel - bucket.level;
    if (available < unitsPerRequest) {
        const auto retryAfterMillis = DivideRoundedUp(unitsPerRequest - available, config.requestsPerInterval);
        return Deny(policyName, "rate-limited", retryAfterMillis);
    }

    bucket.level += tokenBucket ? -unitsPerRequest : unitsPerRequest;
    ++admitted_;
    return {true, (available - unitsPerRequest) / unitsPerRequest, 0, policyName, {}};
}

std::vector<std::string> RateLimiter::ListPolicies() const {
    std::lock_guard<std::mutex> lock(mutex_);
    std::vector<std::string> names;
    names.reserve(policies_.size());
    for (const auto& entry : policies_) names.push_back(entry.first);
    return names;
}

std::vector<RatePolicy> RateLimiter::ActiveRules() const {
    std::lock_guard<std::mutex> lock(mutex_);
    std::vector<RatePolicy> rules;
    if (state_ == LimiterState::Ready) {
        for (const auto& entry : policies_) rules.push_back(entry.second.config);
    }
    return rules;
}

RateLimiterSnapshot RateLimiter::Snapshot() const {
    std::lock_guard<std::mutex> lock(mutex_);
    RateLimiterSnapshot snapshot{state_, policies_.size(), 0, admitted_, denied_};
    for (const auto& entry : policies_) snapshot.keys += entry.second.buckets.size();
    return snapshot;
}

} // namespace ValveCore
