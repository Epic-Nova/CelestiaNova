#pragma once

#include "GatewayProtocol.h"

#include <chrono>
#include <cstddef>
#include <map>
#include <mutex>
#include <optional>
#include <string>
#include <string_view>

namespace Gateway {

inline constexpr auto ProviderVerifyPath = "/providers/v1/verify";
inline constexpr auto ProviderActionPath = "/providers/v1/action";

class ProviderRouting {
public:
    ProviderRouting();

    void Authorize(std::string_view authorization) const;
    Json Verify(const Json& request);
    Json Perform(const Json& request);

private:
    struct Target {
        std::string origin;
        std::string credential;
        std::string caFile;
    };

    struct Placement {
        std::string host;
        std::string version;
        std::string sha256;
        std::chrono::steady_clock::time_point expires;
    };

    static Json Post(const Target& target, const char* path, const Json& payload, std::size_t maximumReply);
    Placement Resolve(const std::string& provider);

    std::string parentCredential_;
    std::optional<Target> primary_;
    std::map<std::string, Target> hosts_;
    std::map<std::string, Placement> placements_;
    std::mutex mutex_;
};

} // namespace Gateway
