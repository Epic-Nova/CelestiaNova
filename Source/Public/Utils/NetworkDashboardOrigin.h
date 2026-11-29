#pragma once

#include <cstdlib>
#include <regex>
#include <string>

namespace Core {

inline std::string NetworkDashboardOrigin() {
    const auto* configured = std::getenv("CELESTIA_NETWORK_DASHBOARD_ORIGIN");
    if (!configured) return {};
    const std::string origin(configured);
    if (origin.size() > 300) return {};
    static const std::regex https(R"(https://[A-Za-z0-9][A-Za-z0-9.-]{0,252}(?::[0-9]{1,5})?)");
    if (std::regex_match(origin, https)) return origin;
    const auto* testMode = std::getenv("CELESTIA_LOCAL_TEST_MODE");
    static const std::regex loopback(R"(http://(?:127\.0\.0\.1|localhost)(?::[0-9]{1,5})?)");
    return testMode && std::string(testMode) == "1" && std::regex_match(origin, loopback) ? origin : std::string{};
}

inline bool IsLocalNetworkDashboardRequest(const std::string& url) {
    if (url.rfind("http://", 0) != 0) return false;
    const auto origin = NetworkDashboardOrigin();
    if (origin.empty() || url.size() > 2048 || url.find_first_of("\\#\r\n") != std::string::npos) return false;
    return url.rfind(origin + "/api/auth/v1/", 0) == 0 || url.rfind(origin + "/api/cdn/v1/", 0) == 0;
}

} // namespace Core
