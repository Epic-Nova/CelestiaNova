#pragma once
#include <cstdlib>
#include <algorithm>
#include <string>

namespace Core::LocalAgentEndpointPolicy {
inline bool Enabled() {
    const auto enabled = [](const char* name) { const auto* value = std::getenv(name); return value && std::string(value) == "1"; };
    return enabled("CELESTIA_LOCAL_INTEGRATION") || enabled("CELESTIA_LOCAL_TEST_MODE");
}
// The developer allowlist enables only the two dedicated loopback agents. It
// never grants arbitrary HTTP, alternate authorities, redirects or OAuth hosts.
inline bool Allows(const std::string& url, const std::string& configured, bool enabled) {
    if (!enabled || url.size() > 2048 || url.find_first_of("\r\n\\?#%") != std::string::npos ||
        url.find("..") != std::string::npos || std::any_of(url.begin(), url.end(), [](unsigned char c) { return c <= 32 || c == 127; })) return false;
    for (const auto* base : {"http://127.0.0.1:9181", "http://127.0.0.1:9182"}) {
        const std::string root(base);
        if (url.rfind(root + "/api/v1/", 0) != 0) continue;
        std::size_t start = 0;
        while (start <= configured.size()) {
            const auto end = configured.find(',', start);
            if (configured.substr(start, end == std::string::npos ? end : end - start) == root) return true;
            if (end == std::string::npos) break;
            start = end + 1;
        }
    }
    return false;
}
inline bool Allows(const std::string& url) {
    const auto* configured = std::getenv("CELESTIA_LOCAL_AGENT_ENDPOINTS");
    return Allows(url, configured ? configured : "", Enabled());
}
}
