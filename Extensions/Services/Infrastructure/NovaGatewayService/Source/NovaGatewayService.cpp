#ifdef _WIN32
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
#include <winhttp.h>
#endif

#include "NovaGatewayService.h"
#include "WorkloadGatewayRuntime.h"
#include "CertificateProvider.h"
#include "Core/ExtensionRegistry.h"
#include "Core/NovaLog.h"
#include "ExtensionSpecific/ILocalIngressPolicy.h"
#include <algorithm>
#include <atomic>
#include <charconv>
#include <chrono>
#include <cctype>
#include <cstdint>
#include <cstdlib>
#include <ctime>
#include <iomanip>
#include <sstream>
#include <thread>
#include <vector>

struct LocalGatewayRuntime {
    std::atomic<bool> enabled{false}, running{false}, listening{false}, failed{false};
    std::atomic<bool> probed{false}, authAvailable{false}, siteAvailable{false};
    std::atomic<std::int64_t> lastProbe{0};
    Core::ILocalIngressPolicy* policy = nullptr;
    std::thread worker;
};

namespace {
using Clock = std::chrono::steady_clock;
constexpr std::size_t MaxHeaderBytes = 32 * 1024;
constexpr std::size_t MaxBodyBytes = 1024 * 1024;
constexpr std::size_t MaxResponseBytes = 16 * 1024 * 1024;

std::string Lower(std::string value) {
    std::transform(value.begin(), value.end(), value.begin(), [](unsigned char character) { return static_cast<char>(std::tolower(character)); });
    return value;
}

std::string Trim(std::string value) {
    const auto first = value.find_first_not_of(" \t");
    if (first == std::string::npos) return {};
    return value.substr(first, value.find_last_not_of(" \t") - first + 1);
}

bool ParseLength(const std::string& value, std::size_t& length) {
    const auto parsed = std::from_chars(value.data(), value.data() + value.size(), length);
    return !value.empty() && parsed.ec == std::errc{} && parsed.ptr == value.data() + value.size();
}

std::string ProbeTimestamp(std::int64_t timestamp) {
    if (timestamp <= 0) return {};
    const auto value = static_cast<std::time_t>(timestamp); std::tm time{};
#ifdef _WIN32
    gmtime_s(&time, &value);
#else
    gmtime_r(&value, &time);
#endif
    std::ostringstream result; result << std::put_time(&time, "%Y-%m-%dT%H:%M:%SZ"); return result.str();
}

#ifdef _WIN32
class Socket {
public:
    explicit Socket(SOCKET socket) : value_(socket) {}
    ~Socket() { if (value_ != INVALID_SOCKET) ::closesocket(value_); }
    Socket(const Socket&) = delete; Socket& operator=(const Socket&) = delete;
    SOCKET Get() const { return value_; }
private:
    SOCKET value_;
};

class InternetHandle {
public:
    explicit InternetHandle(HINTERNET handle) : value_(handle) {}
    ~InternetHandle() { if (value_) ::WinHttpCloseHandle(value_); }
    InternetHandle(const InternetHandle&) = delete; InternetHandle& operator=(const InternetHandle&) = delete;
    HINTERNET Get() const { return value_; }
private:
    HINTERNET value_;
};

std::wstring Wide(const std::string& input) {
    if (input.empty()) return {};
    const int count = ::MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, input.data(), static_cast<int>(input.size()), nullptr, 0);
    if (count <= 0) return {};
    std::wstring output(count, L'\0');
    if (::MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, input.data(), static_cast<int>(input.size()), output.data(), count) != count) return {};
    return output;
}

std::string Utf8(const std::wstring& input) {
    if (input.empty()) return {};
    const int count = ::WideCharToMultiByte(CP_UTF8, 0, input.data(), static_cast<int>(input.size()), nullptr, 0, nullptr, nullptr);
    if (count <= 0) return {};
    std::string output(count, '\0');
    ::WideCharToMultiByte(CP_UTF8, 0, input.data(), static_cast<int>(input.size()), output.data(), count, nullptr, nullptr);
    return output;
}

int WaitSocket(SOCKET socket, bool write) {
    fd_set set; FD_ZERO(&set); FD_SET(socket, &set); timeval timeout{0, 200000};
    return ::select(0, write ? nullptr : &set, write ? &set : nullptr, nullptr, &timeout);
}

bool SendAll(SOCKET socket, const std::string& bytes, const std::atomic<bool>& running) {
    std::size_t offset = 0; const auto deadline = Clock::now() + std::chrono::seconds(5);
    while (offset < bytes.size() && running.load() && Clock::now() < deadline) {
        const int ready = WaitSocket(socket, true); if (ready < 0) return false; if (ready == 0) continue;
        const auto count = static_cast<int>(std::min<std::size_t>(bytes.size() - offset, 64 * 1024));
        const int sent = ::send(socket, bytes.data() + offset, count, 0); if (sent <= 0) return false; offset += sent;
    }
    return offset == bytes.size();
}

struct ProxyResponse {
    int status = 502;
    std::string reason = "Bad Gateway";
    std::vector<std::pair<std::string, std::string>> headers;
    std::string body = R"({"error":"local_upstream_unavailable"})";
};

ProxyResponse ErrorResponse(int status, const std::string& code) {
    ProxyResponse result; result.status = status;
    result.reason = status == 400 ? "Bad Request" : status == 403 ? "Forbidden" : status == 405 ? "Method Not Allowed" :
        status == 408 ? "Request Timeout" : status == 413 ? "Content Too Large" : status == 417 ? "Expectation Failed" :
        status == 429 ? "Too Many Requests" : status == 431 ? "Request Header Fields Too Large" : status == 503 ? "Service Unavailable" : "Bad Gateway";
    result.headers = {{"Content-Type", "application/json"}, {"Cache-Control", "no-store"}, {"X-Content-Type-Options", "nosniff"}};
    if (status == 429) result.headers.emplace_back("Retry-After", "1");
    result.body = "{\"error\":\"" + code + "\"}"; return result;
}

bool HopHeader(const std::string& name) {
    return name == "connection" || name == "proxy-connection" || name == "keep-alive" || name == "transfer-encoding" ||
        name == "te" || name == "trailer" || name == "upgrade" || name == "proxy-authenticate" || name == "proxy-authorization";
}

ProxyResponse Forward(const Core::LocalIngressRequest& request, const std::string& body) {
    const INTERNET_PORT port = request.target.compare(0, 8, "/api/v1/") == 0 ? 8000 : 80;
    const auto target = Wide(request.target); const auto method = Wide(request.method);
    if (target.empty() || method.empty()) return ErrorResponse(400, "invalid_request_encoding");
    const InternetHandle session(::WinHttpOpen(L"CelestiaNova-LocalGateway/1", WINHTTP_ACCESS_TYPE_NO_PROXY, WINHTTP_NO_PROXY_NAME, WINHTTP_NO_PROXY_BYPASS, 0));
    if (!session.Get()) return ErrorResponse(502, "local_upstream_unavailable");
    ::WinHttpSetTimeouts(session.Get(), 1000, 2000, 5000, 15000);
    const InternetHandle connection(::WinHttpConnect(session.Get(), L"127.0.0.1", port, 0));
    if (!connection.Get()) return ErrorResponse(502, "local_upstream_unavailable");
    const InternetHandle upstream(::WinHttpOpenRequest(connection.Get(), method.c_str(), target.c_str(), nullptr, WINHTTP_NO_REFERER, WINHTTP_DEFAULT_ACCEPT_TYPES, WINHTTP_FLAG_ESCAPE_DISABLE));
    if (!upstream.Get()) return ErrorResponse(502, "local_upstream_unavailable");
    DWORD disabled = WINHTTP_DISABLE_REDIRECTS | WINHTTP_DISABLE_COOKIES;
    DWORD redirectPolicy = WINHTTP_OPTION_REDIRECT_POLICY_NEVER; DWORD autologon = WINHTTP_AUTOLOGON_SECURITY_LEVEL_HIGH;
    if (!::WinHttpSetOption(upstream.Get(), WINHTTP_OPTION_DISABLE_FEATURE, &disabled, sizeof(disabled)) ||
        !::WinHttpSetOption(upstream.Get(), WINHTTP_OPTION_REDIRECT_POLICY, &redirectPolicy, sizeof(redirectPolicy)) ||
        !::WinHttpSetOption(upstream.Get(), WINHTTP_OPTION_AUTOLOGON_POLICY, &autologon, sizeof(autologon))) return ErrorResponse(502, "local_upstream_unavailable");
    std::wstring headers;
    for (const auto& [name, value] : request.headers) {
        const auto lowered = Lower(name);
        if (HopHeader(lowered) || lowered == "host" || lowered == "content-length" || lowered == "expect" || lowered == "forwarded" || lowered.compare(0, 12, "x-forwarded-") == 0) continue;
        const auto line = Wide(name + ": " + value + "\r\n"); if (line.empty()) return ErrorResponse(400, "invalid_request_encoding"); headers += line;
    }
    headers += L"Host: 127.0.0.1:9081\r\nX-Forwarded-For: 127.0.0.1\r\nX-Forwarded-Proto: http\r\n";
    if (!::WinHttpSendRequest(upstream.Get(), headers.c_str(), static_cast<DWORD>(headers.size()), body.empty() ? WINHTTP_NO_REQUEST_DATA : const_cast<char*>(body.data()), static_cast<DWORD>(body.size()), static_cast<DWORD>(body.size()), 0) ||
        !::WinHttpReceiveResponse(upstream.Get(), nullptr)) return ErrorResponse(502, "local_upstream_unavailable");
    DWORD status = 0; DWORD statusSize = sizeof(status);
    if (!::WinHttpQueryHeaders(upstream.Get(), WINHTTP_QUERY_STATUS_CODE | WINHTTP_QUERY_FLAG_NUMBER, WINHTTP_HEADER_NAME_BY_INDEX, &status, &statusSize, WINHTTP_NO_HEADER_INDEX)) return ErrorResponse(502, "local_upstream_unavailable");
    if (status < 200 || status > 599) return ErrorResponse(502, "unsupported_upstream_response");
    ProxyResponse result; result.status = static_cast<int>(status); result.reason = "Upstream Response"; result.body.clear();
    DWORD headerSize = 0; ::WinHttpQueryHeaders(upstream.Get(), WINHTTP_QUERY_RAW_HEADERS_CRLF, WINHTTP_HEADER_NAME_BY_INDEX, nullptr, &headerSize, WINHTTP_NO_HEADER_INDEX);
    if (headerSize == 0 || headerSize > 64 * 1024) return ErrorResponse(502, "upstream_headers_too_large");
    std::wstring rawHeaders(headerSize / sizeof(wchar_t), L'\0');
    if (!::WinHttpQueryHeaders(upstream.Get(), WINHTTP_QUERY_RAW_HEADERS_CRLF, WINHTTP_HEADER_NAME_BY_INDEX, rawHeaders.data(), &headerSize, WINHTTP_NO_HEADER_INDEX)) return ErrorResponse(502, "local_upstream_unavailable");
    std::istringstream lines(Utf8(rawHeaders)); std::string line; std::getline(lines, line);
    std::vector<std::string> connectionHeaders; std::vector<std::pair<std::string, std::string>> parsedHeaders;
    while (std::getline(lines, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        const auto separator = line.find(':'); if (separator == std::string::npos) continue;
        auto name = line.substr(0, separator); auto value = Trim(line.substr(separator + 1));
        if (value.find('\0') != std::string::npos || value.find('\r') != std::string::npos || value.find('\n') != std::string::npos) return ErrorResponse(502, "invalid_upstream_headers");
        if (Lower(name) == "connection") { std::istringstream tokens(value); std::string token; while (std::getline(tokens, token, ',')) connectionHeaders.push_back(Lower(Trim(token))); }
        parsedHeaders.emplace_back(std::move(name), std::move(value));
    }
    for (const auto& header : parsedHeaders) {
        const auto name = Lower(header.first);
        if (HopHeader(name) || std::find(connectionHeaders.begin(), connectionHeaders.end(), name) != connectionHeaders.end() || (name == "content-length" && request.method != "HEAD")) continue;
        result.headers.push_back(header);
    }
    const auto deadline = Clock::now() + std::chrono::seconds(30);
    if (request.method != "HEAD") {
        char buffer[16 * 1024]; DWORD received = 0;
        do {
            if (Clock::now() > deadline || !::WinHttpReadData(upstream.Get(), buffer, sizeof(buffer), &received)) return ErrorResponse(502, "local_upstream_unavailable");
            if (result.body.size() + received > MaxResponseBytes) return ErrorResponse(502, "upstream_response_too_large");
            result.body.append(buffer, received);
        } while (received != 0);
    }
    return result;
}

bool ProbePort(INTERNET_PORT port) {
    const InternetHandle session(::WinHttpOpen(L"CelestiaNova-LocalHealth/1", WINHTTP_ACCESS_TYPE_NO_PROXY, WINHTTP_NO_PROXY_NAME, WINHTTP_NO_PROXY_BYPASS, 0));
    if (!session.Get()) return false; ::WinHttpSetTimeouts(session.Get(), 1000, 1000, 1000, 1000);
    const InternetHandle connection(::WinHttpConnect(session.Get(), L"127.0.0.1", port, 0)); if (!connection.Get()) return false;
    const InternetHandle request(::WinHttpOpenRequest(connection.Get(), L"GET", L"/up", nullptr, WINHTTP_NO_REFERER, WINHTTP_DEFAULT_ACCEPT_TYPES, 0)); if (!request.Get()) return false;
    DWORD policy = WINHTTP_OPTION_REDIRECT_POLICY_NEVER; DWORD disabled = WINHTTP_DISABLE_REDIRECTS | WINHTTP_DISABLE_COOKIES;
    ::WinHttpSetOption(request.Get(), WINHTTP_OPTION_REDIRECT_POLICY, &policy, sizeof(policy)); ::WinHttpSetOption(request.Get(), WINHTTP_OPTION_DISABLE_FEATURE, &disabled, sizeof(disabled));
    if (!::WinHttpSendRequest(request.Get(), WINHTTP_NO_ADDITIONAL_HEADERS, 0, WINHTTP_NO_REQUEST_DATA, 0, 0, 0) || !::WinHttpReceiveResponse(request.Get(), nullptr)) return false;
    DWORD status = 0; DWORD size = sizeof(status);
    return ::WinHttpQueryHeaders(request.Get(), WINHTTP_QUERY_STATUS_CODE | WINHTTP_QUERY_FLAG_NUMBER, WINHTTP_HEADER_NAME_BY_INDEX, &status, &size, WINHTTP_NO_HEADER_INDEX) && status == 200;
}

void RefreshProbes(LocalGatewayRuntime& runtime) {
    runtime.authAvailable.store(ProbePort(8000)); runtime.siteAvailable.store(ProbePort(80));
    runtime.lastProbe.store(static_cast<std::int64_t>(std::time(nullptr))); runtime.probed.store(true);
}

bool ReadRequest(SOCKET socket, const std::atomic<bool>& running, const std::string& peer, Core::LocalIngressRequest& request, std::string& body, int& error) {
    const auto deadline = Clock::now() + std::chrono::seconds(5); std::string received; char buffer[8192]; std::size_t delimiter = std::string::npos;
    while (running.load() && Clock::now() < deadline) {
        const int ready = WaitSocket(socket, false); if (ready < 0) return false; if (ready == 0) continue;
        const int count = ::recv(socket, buffer, sizeof(buffer), 0); if (count <= 0) return false;
        received.append(buffer, count); delimiter = received.find("\r\n\r\n"); if (delimiter != std::string::npos) break;
        if (received.size() > MaxHeaderBytes) { error = 431; return false; }
    }
    if (delimiter == std::string::npos) { error = 408; return false; }
    if (delimiter > MaxHeaderBytes) { error = 431; return false; }
    std::istringstream headers(received.substr(0, delimiter)); std::string line; if (!std::getline(headers, line)) return false;
    if (!line.empty() && line.back() == '\r') line.pop_back();
    std::istringstream start(line); std::string extra; if (!(start >> request.method >> request.target >> request.version) || (start >> extra)) return false;
    request.peerAddress = peer; std::size_t length = 0; bool lengthFound = false;
    while (std::getline(headers, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back(); if (line.empty() || line.front() == ' ' || line.front() == '\t') return false;
        const auto separator = line.find(':'); if (separator == std::string::npos) return false;
        const std::string name = line.substr(0, separator); const std::string value = Trim(line.substr(separator + 1));
        if (Lower(name) == "content-length") { if (lengthFound || !ParseLength(value, length)) return false; lengthFound = true; }
        request.headers.emplace_back(name, value);
    }
    if (length > MaxBodyBytes) { error = 413; return false; } request.bodyBytes = length;
    for (const auto& header : request.headers) if (Lower(header.first) == "transfer-encoding") return false;
    body = received.substr(delimiter + 4); if (body.size() > length) return false;
    while (body.size() < length && running.load() && Clock::now() < deadline) {
        const int ready = WaitSocket(socket, false); if (ready < 0) return false; if (ready == 0) continue;
        const int count = ::recv(socket, buffer, static_cast<int>(std::min<std::size_t>(sizeof(buffer), length - body.size())), 0);
        if (count <= 0) return false; body.append(buffer, count);
    }
    if (body.size() != length) { error = 408; return false; } return true;
}

void SendResponse(SOCKET socket, ProxyResponse response, const std::string& method, const std::atomic<bool>& running) {
    std::string headers = "HTTP/1.1 " + std::to_string(response.status) + " " + response.reason + "\r\n"; bool hasLength = false;
    for (const auto& header : response.headers) { if (Lower(header.first) == "content-length") hasLength = true; headers += header.first + ": " + header.second + "\r\n"; }
    if (!hasLength) headers += "Content-Length: " + std::to_string(response.body.size()) + "\r\n";
    headers += "Connection: close\r\n\r\n";
    SendAll(socket, headers, running); if (method != "HEAD") SendAll(socket, response.body, running);
}

void RunGateway(NovaGatewayServiceModule& module, LocalGatewayRuntime& runtime) {
    WSADATA data{}; if (::WSAStartup(MAKEWORD(2, 2), &data) != 0) { runtime.failed.store(true); runtime.running.store(false); return; }
    struct Cleanup { ~Cleanup() { ::WSACleanup(); } } cleanup;
    const Socket listener(::socket(AF_INET, SOCK_STREAM, IPPROTO_TCP)); const auto server = listener.Get();
    if (server == INVALID_SOCKET) { runtime.failed.store(true); runtime.running.store(false); return; }
    int exclusive = 1; ::setsockopt(server, SOL_SOCKET, SO_EXCLUSIVEADDRUSE, reinterpret_cast<const char*>(&exclusive), sizeof(exclusive));
    sockaddr_in address{}; address.sin_family = AF_INET; address.sin_port = htons(9081); address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (::bind(server, reinterpret_cast<sockaddr*>(&address), sizeof(address)) != 0 || ::listen(server, 16) != 0) { runtime.failed.store(true); runtime.running.store(false); NOVA_LOG("[NovaGatewayService] Local listener bind failed.", LogType::Error); return; }
    runtime.listening.store(true); RefreshProbes(runtime); auto nextProbe = Clock::now() + std::chrono::seconds(30);
    NOVA_LOG("[NovaGatewayService] Local proxy listening on loopback port 9081.", LogType::Log);
    while (runtime.running.load()) {
        if (Clock::now() >= nextProbe) { RefreshProbes(runtime); nextProbe = Clock::now() + std::chrono::seconds(30); }
        const int ready = WaitSocket(server, false); if (ready < 0) { runtime.failed.store(true); break; } if (ready == 0) continue;
        sockaddr_in peer{}; int peerSize = sizeof(peer); const Socket connection(::accept(server, reinterpret_cast<sockaddr*>(&peer), &peerSize)); if (connection.Get() == INVALID_SOCKET) continue;
        DWORD timeout = 5000; ::setsockopt(connection.Get(), SOL_SOCKET, SO_RCVTIMEO, reinterpret_cast<const char*>(&timeout), sizeof(timeout)); ::setsockopt(connection.Get(), SOL_SOCKET, SO_SNDTIMEO, reinterpret_cast<const char*>(&timeout), sizeof(timeout));
        const std::string peerAddress = ntohl(peer.sin_addr.s_addr) == INADDR_LOOPBACK ? "127.0.0.1" : "non-loopback";
        if (!module.IsRequestAllowed(peerAddress)) { SendResponse(connection.Get(), ErrorResponse(429, "local_rate_limit"), "GET", runtime.running); continue; }
        Core::LocalIngressRequest request; std::string body; int error = 400;
        if (!ReadRequest(connection.Get(), runtime.running, peerAddress, request, body, error)) { SendResponse(connection.Get(), ErrorResponse(error, error == 408 ? "request_timeout" : error == 431 ? "headers_too_large" : error == 413 ? "request_body_too_large" : "bad_request"), request.method, runtime.running); continue; }
        const auto decision = runtime.policy->EvaluateLocalIngress(request); if (!decision.allowed) { SendResponse(connection.Get(), ErrorResponse(decision.statusCode, decision.reason), request.method, runtime.running); continue; }
        const auto path = request.target.substr(0, request.target.find('?'));
        if (path == "/_celestia/health") {
            const auto health = module.GetHealthSnapshot(); ProxyResponse response = ErrorResponse(health.status == "healthy" ? 200 : 503, "local_gateway_not_ready");
            response.body = "{\"status\":\"" + health.status + "\",\"listener\":true,\"ingress_policy\":" + (runtime.policy->IsLocalIngressPolicyActive() ? "true" : "false") + ",\"auth_upstream\":" + (runtime.authAvailable.load() ? "true" : "false") + ",\"site_upstream\":" + (runtime.siteAvailable.load() ? "true" : "false") + "}";
            SendResponse(connection.Get(), std::move(response), request.method, runtime.running); continue;
        }
        SendResponse(connection.Get(), Forward(request, body), request.method, runtime.running);
    }
    runtime.listening.store(false); runtime.running.store(false);
}
#endif
} // namespace

NovaGatewayServiceModule::NovaGatewayServiceModule() : RateLimitManager_(std::make_unique<Utils::RateLimitManager>(100.0 / 60.0, 150.0)), Runtime_(std::make_unique<LocalGatewayRuntime>()) {}
NovaGatewayServiceModule::~NovaGatewayServiceModule() { ShutdownModule(); }

void NovaGatewayServiceModule::StartupModule() {
    const auto* stateDirectory = std::getenv("GATEWAY_STATE_DIRECTORY");
    if (stateDirectory && *stateDirectory && !WorkloadRuntime_) {
        WorkloadRuntime_ = Gateway::StartWorkloadGateway(
            Core::ExtensionRegistry::Instance().GetExtensionDescriptorPath("novagatewayservice"),
            dynamic_cast<KeyForge::ICertificateProvider*>(Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("keyforge")));
        NOVA_LOG("[NovaGatewayService] Versioned workload gateway is listening.", LogType::Log);
    }
    const char* enabled = std::getenv("CELESTIA_LOCAL_INTEGRATION"); Runtime_->enabled.store(enabled && std::string(enabled) == "1");
    if (!Runtime_->enabled.load() || Runtime_->worker.joinable()) return;
    Runtime_->policy = dynamic_cast<Core::ILocalIngressPolicy*>(Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("novafirewallservice"));
    if (!Runtime_->policy || !Runtime_->policy->IsLocalIngressPolicyActive()) { Runtime_->failed.store(true); return; }
#ifdef _WIN32
    Runtime_->running.store(true);
    try { Runtime_->worker = std::thread([this] { try { RunGateway(*this, *Runtime_); } catch (...) { Runtime_->failed.store(true); Runtime_->listening.store(false); Runtime_->running.store(false); NOVA_LOG("[NovaGatewayService] Local gateway worker failed.", LogType::Error); } }); }
    catch (...) { Runtime_->failed.store(true); Runtime_->running.store(false); }
#else
    Runtime_->failed.store(true);
#endif
}

void NovaGatewayServiceModule::ShutdownModule() {
    WorkloadRuntime_.reset();
    Runtime_->running.store(false); if (Runtime_->worker.joinable()) Runtime_->worker.join(); Runtime_->listening.store(false);
}

bool NovaGatewayServiceModule::IsRequestAllowed(const std::string& identityKey) { return RateLimitManager_->Allow(identityKey); }
void NovaGatewayServiceModule::SyncRateLimits() { /* Local mode has no distributed rate-limit backend. */ }

Core::NovaCapabilityDescriptor NovaGatewayServiceModule::GetCapabilityDescriptor() const {
    Core::NovaCapabilityDescriptor descriptor; descriptor.providerId = "novagatewayservice"; descriptor.displayName = "NovaGatewayService";
    descriptor.description = "Versioned workload gateway and optional Windows loopback proxy.";
    descriptor.serviceCapabilities = {"gateway.local.proxy", "gateway.local.health", "gateway.ratelimit.loopback",
                                      "gateway.config.read", "gateway.config.write"};
    descriptor.healthEndpoints = {"/_celestia/health", "/gateway/v1/status"};
    return descriptor;
}

Core::NovaHealthSnapshot NovaGatewayServiceModule::GetHealthSnapshot() const {
    if (WorkloadRuntime_ && !Runtime_->enabled.load()) {
        const auto ready = WorkloadRuntime_->IsReady();
        return {ready ? "healthy" : "unhealthy", ready ? "Versioned workload gateway is listening."
                                                     : "Versioned workload gateway is unavailable.",
                ProbeTimestamp(std::time(nullptr))};
    }
    const auto probeTime = Runtime_->lastProbe.load();
    Core::NovaHealthSnapshot health; health.updatedAtUtc = ProbeTimestamp(probeTime);
    if (!Runtime_->enabled.load()) { health.status = "unknown"; health.summary = "Local gateway is disabled."; }
    else if (Runtime_->failed.load()) { health.status = "unhealthy"; health.summary = "Local gateway could not start or encountered a listener failure."; }
    else if (!Runtime_->listening.load() || !Runtime_->policy || !Runtime_->policy->IsLocalIngressPolicyActive()) { health.status = "unknown"; health.summary = "Local gateway is not listening with an active ingress policy."; }
    else if (!Runtime_->probed.load()) { health.status = "unknown"; health.summary = "Local gateway is waiting for its first upstream readiness checks."; }
    else if (std::time(nullptr) - probeTime > 90 || probeTime > std::time(nullptr) + 30) { health.status = "degraded"; health.summary = "Local application readiness measurements are no longer current."; }
    else if (!Runtime_->authAvailable.load() || !Runtime_->siteAvailable.load()) { health.status = "degraded"; health.summary = "Local gateway is listening but an application readiness probe failed."; }
    else { health.status = "healthy"; health.summary = "Loopback proxy and ingress policy are active; both local application readiness probes succeeded."; }
    return health;
}

NOVA_DECLARE_MODULE_FACTORY(NOVA_EXPORT, NovaGatewayServiceModule)
