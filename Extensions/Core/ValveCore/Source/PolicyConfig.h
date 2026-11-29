#pragma once

#include "Core/ExtensionDescriptorJson.h"
#include "RateLimiter.h"

namespace ValveCore {

// The host provides the descriptor JSON parser. Policy parsing remains local
// to ValveCore, and the limiter itself consumes only typed standard C++ values.
inline std::vector<RatePolicy> ReadPolicies(const nlohmann::json& descriptor) {
    if (!descriptor.is_object() || !descriptor.contains("optional") || !descriptor["optional"].is_object()) return {};
    const auto& metadata = descriptor["optional"];
    if (!metadata.contains("rateLimitPolicies")) return {};
    const auto& configurations = metadata["rateLimitPolicies"];
    if (!configurations.is_array() || configurations.empty() || configurations.size() > MaxPolicies) return {};

    std::vector<RatePolicy> policies;
    policies.reserve(configurations.size());
    for (const auto& config : configurations) {
        if (!config.is_object() || config.size() != 6 || !config.contains("name") || !config["name"].is_string()
            || !config.contains("algorithm") || !config["algorithm"].is_string()) return {};
        const auto& algorithm = config["algorithm"].get_ref<const std::string&>();
        if (algorithm != "token-bucket" && algorithm != "leaky-bucket") return {};
        const auto readPositiveInteger = [&config](const char* name, std::int64_t maximum) -> std::int64_t {
            if (!config.contains(name)) return 0;
            const auto& value = config[name];
            return value.is_number_integer() && value >= 1 && value <= maximum ? value.get<std::int64_t>() : 0;
        };
        const auto capacity = readPositiveInteger("capacity", MaxRequestCount);
        const auto requests = readPositiveInteger("requestsPerInterval", MaxRequestCount);
        const auto interval = readPositiveInteger("intervalMillis", MaxIntervalMillis);
        const auto maxKeys = readPositiveInteger("maxKeys", MaxTrackedKeys);
        if (!capacity || !requests || !interval || !maxKeys) return {};
        policies.push_back({config["name"].get<std::string>(),
                            algorithm == "token-bucket" ? Algorithm::TokenBucket : Algorithm::LeakyBucket,
                            capacity, requests, interval, static_cast<std::size_t>(maxKeys)});
    }
    return policies;
}

} // namespace ValveCore
