#include "Core/IExtensionInterface.h"
#include "ExtensionSpecific/ISecureHttpTransport.h"
#include "VerifiedArtifactTransport.h"

#if !defined(_WIN32)
#include "Utils/LocalAgentEndpointPolicy.h"
#include "Utils/NetworkDashboardOrigin.h"
#include <httplib.h>

#include <algorithm>
#include <chrono>
#include <cstdlib>
#include <optional>
#include <regex>
#include <set>
#include <string_view>
#endif

namespace {

#if !defined(_WIN32)
constexpr std::size_t MaxBodyBytes = 1024 * 1024;
constexpr std::size_t MaxHeaderBytes = 32 * 1024;

std::string Lower(std::string_view value) {
    auto lower = std::string(value);
    for (auto& c : lower) {
        if (c >= 'A' && c <= 'Z') c = static_cast<char>(c + 'a' - 'A');
    }
    return lower;
}

bool IsConfiguredLocalAuth(const std::string& url, std::string_view origin, std::string_view path) {
    const auto* test = std::getenv("CELESTIA_LOCAL_TEST_MODE");
    const auto* auth = std::getenv("CELESTIA_AUTH_API_BASE_URL");
    return (test && std::string_view(test) == "1" && auth && origin == auth &&
        path.rfind("/api/v1/", 0) == 0 && path.find("..") == std::string_view::npos &&
        path.find('%') == std::string_view::npos) || Core::LocalAgentEndpointPolicy::Allows(url) ||
        Core::IsLocalNetworkDashboardRequest(url);
}

struct Target {
    std::string origin;
    std::string path;
};

std::optional<Target> CheckTarget(const std::string& url) {
    if (url.size() > 2048 || url.find_first_of("\\#") != std::string::npos ||
        std::any_of(url.begin(), url.end(), [](unsigned char c) { return c <= 32 || c >= 127; })) return std::nullopt;
    const bool tls = url.rfind("https://", 0) == 0;
    if (!tls && url.rfind("http://", 0) != 0) return std::nullopt;
    const auto start = tls ? 8U : 7U;
    const auto end = url.find('/', start);
    const auto authority = url.substr(start, end == std::string::npos ? end : end - start);
    static const std::regex host(R"(^(?:[A-Za-z0-9][A-Za-z0-9.-]{0,252}|\[[0-9A-Fa-f:]{2,39}\])(?::([0-9]{1,5}))?$)");
    std::smatch match;
    if (!std::regex_match(authority, match, host)) return std::nullopt;
    if (match[1].matched) {
        const auto port = std::stoi(match[1].str());
        if (port < 1 || port > 65535) return std::nullopt;
    }
    Target target{url.substr(0, end), end == std::string::npos ? "/" : url.substr(end)};
    if (!tls && !IsConfiguredLocalAuth(url, target.origin, target.path)) return std::nullopt;
    return target;
}

bool AssignHeaders(const std::map<std::string, std::string>& headers, httplib::Request& outgoing) {
    if (headers.size() > 24) return false;
    std::size_t size = 0;
    std::set<std::string> used;
    for (const auto& [name, value] : headers) {
        if (name.empty() || name.size() > 64 || value.size() > MaxHeaderBytes) return false;
        size += name.size() + value.size();
        if (size > MaxHeaderBytes) return false;
        const auto key = Lower(name);
        if ((key != "accept" && key != "authorization" && key != "content-type" &&
             key != "x-epic-nova-auth-operation") ||
            !used.insert(key).second || std::any_of(value.begin(), value.end(), [](unsigned char c) {
                return c < 32 || c >= 127;
            })) return false;
        outgoing.set_header(name, value);
    }
    return true;
}

Core::SecureHttpsResponse Failure(const char* reason) {
    return {false, 0, {}, reason};
}

Core::SecureHttpsResponse Send(const Core::SecureHttpsRequest& request) {
    if (!Core::IsSecureHttpMethod(request.method) ||
        ((request.method == "GET" || request.method == "HEAD") && !request.body.empty()) ||
        request.body.size() > MaxBodyBytes ||
        request.timeoutMs == 0 || request.timeoutMs > 30000 ||
        request.maxResponseBytes == 0 || request.maxResponseBytes > MaxBodyBytes) {
        return Failure("Rejected invalid secure HTTP request.");
    }
    const auto target = CheckTarget(request.url);
    if (!target) return Failure("Rejected insecure or malformed HTTP target.");

    httplib::Request outgoing;
    outgoing.method = request.method;
    outgoing.path = target->path;
    outgoing.body = request.body;
    if (!AssignHeaders(request.headers, outgoing)) return Failure("Rejected unsafe secure HTTP headers.");

    httplib::Client client(target->origin);
    if (!client.is_valid()) return Failure("Secure HTTP connection setup failed.");
    const auto timeout = std::chrono::milliseconds(request.timeoutMs);
    client.enable_server_certificate_verification(true);
    client.enable_server_hostname_verification(true);
    client.set_follow_location(false);
    client.set_connection_timeout(timeout);
    client.set_read_timeout(timeout);
    client.set_write_timeout(timeout);
    client.set_max_timeout(timeout);
    client.set_payload_max_length(request.maxResponseBytes);
    client.set_decompress(false);

    auto response = client.send(outgoing);
    if (!response || response->body.size() > request.maxResponseBytes) return Failure("Secure HTTP request failed.");
    const auto encoding = Lower(response->get_header_value("Content-Encoding"));
    if (!encoding.empty() && encoding != "identity") return Failure("Unsupported secure HTTP response encoding.");
    return {true, static_cast<unsigned long>(response->status), std::move(response->body), {},
            response->get_header_value("Content-Type"),
            response->get_header_value("X-Epic-Nova-Auth-Operation")};
}
#endif

class NovaHttpTransportService final : public IExtensionInterface, public Core::ISecureHttpTransport,
                                      public Core::IVerifiedArtifactTransport {
public:
    void StartupModule() override {}
    void ShutdownModule() override {}

    Core::VerifiedArtifactResult DownloadVerifiedArtifact(const Core::VerifiedArtifactRequest& request,
                                                          const Receiver& receiver) override {
        return NovaArtifactTransport::Download(request, receiver);
    }

    Core::SecureHttpsResponse PerformSecureHttps(const Core::SecureHttpsRequest& request) override {
#if !defined(_WIN32)
        try { return Send(request); }
        catch (const std::exception&) { return Failure("Secure HTTP transport failed."); }
#else
        (void)request;
        return {false, 0, {}, "The Windows HTTPAgent uses its native OS transport."};
#endif
    }
};

} // namespace

NOVA_DECLARE_MODULE_FACTORY(NOVA_EXPORT, NovaHttpTransportService)
