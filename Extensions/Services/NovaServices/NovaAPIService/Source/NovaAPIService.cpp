#ifdef _WIN32
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <winsock2.h>
#include <ws2tcpip.h>
#endif

#include "NovaAPIService.h"

#include "Core/NovaLog.h"
#include "Core/ExtensionRegistry.h"
#include "Core/ProgressTracker.h"
#include "Core/StatusApiSurface.h"
#include "ExtensionSpecific/IStatusSnapshotProvider.h"
#include "ExtensionSpecific/IAuthenticationHealthProvider.h"
#include "ExtensionSpecific/IContentForge.h"
#include "ExtensionSpecific/PublicApiCatalog.h"
#include "../../../../Orchestrators/CoreFrameworkOrchestrator/Source/CoreFrameworkOrchestrator.h"
#include <cstdlib>
#include <algorithm>
#include <chrono>
#include <ctime>
#include <iomanip>
#include <sstream>
#include <json.hpp>

#ifndef _WIN32
#include <arpa/inet.h>
#include <cerrno>
#include <cstring>
#include <netinet/in.h>
#include <sys/select.h>
#include <sys/socket.h>
#include <unistd.h>
#endif

namespace {

#ifdef _WIN32
using StatusSocket = SOCKET;
constexpr StatusSocket InvalidStatusSocket = INVALID_SOCKET;
#else
using StatusSocket = int;
constexpr StatusSocket InvalidStatusSocket = -1;
#endif

class ScopedStatusSocket {
public:
    explicit ScopedStatusSocket(StatusSocket socket) : Value_(socket) {}
    ScopedStatusSocket(const ScopedStatusSocket&) = delete;
    ScopedStatusSocket& operator=(const ScopedStatusSocket&) = delete;
    ~ScopedStatusSocket() {
        if (Value_ == InvalidStatusSocket) return;
#ifdef _WIN32
        ::closesocket(Value_);
#else
        ::close(Value_);
#endif
    }
    StatusSocket Get() const { return Value_; }
private:
    StatusSocket Value_;
};

int WaitForStatusSocket(StatusSocket socket, bool writable) {
    fd_set ready;
    FD_ZERO(&ready);
    FD_SET(socket, &ready);
    timeval timeout{0, 100000};
#ifdef _WIN32
    const int descriptorCount = 0;
#else
    const int descriptorCount = socket + 1;
#endif
    return ::select(descriptorCount, writable ? nullptr : &ready,
        writable ? &ready : nullptr, nullptr, &timeout);
}

void BoundStatusSocketIo(StatusSocket socket) {
#ifdef _WIN32
    const DWORD timeout = 250;
#else
    const timeval timeout{0, 250000};
#endif
    ::setsockopt(socket, SOL_SOCKET, SO_RCVTIMEO, reinterpret_cast<const char*>(&timeout), sizeof(timeout));
    ::setsockopt(socket, SOL_SOCKET, SO_SNDTIMEO, reinterpret_cast<const char*>(&timeout), sizeof(timeout));
}

std::string ReceiveStatusHeaders(StatusSocket socket, const std::atomic<bool>& running, int& status) {
    constexpr std::size_t maximumHeaders = 8192;
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(2);
    std::string request;
    while (running.load() && std::chrono::steady_clock::now() < deadline) {
        if (WaitForStatusSocket(socket, false) <= 0) continue;
        char buffer[1024];
        const auto received = ::recv(socket, buffer,
            static_cast<int>(std::min(sizeof(buffer), maximumHeaders - request.size())), 0);
        if (received <= 0) { status = 400; return {}; }
        request.append(buffer, static_cast<std::size_t>(received));
        if (request.find("\r\n\r\n") != std::string::npos) return request;
        if (request.size() >= maximumHeaders) { status = 431; return {}; }
    }
    status = 408;
    return {};
}

void SendStatusResponse(StatusSocket socket, const std::string& response, const std::atomic<bool>& running) {
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(2);
    std::size_t sent = 0;
    while (running.load() && sent < response.size() && std::chrono::steady_clock::now() < deadline) {
        if (WaitForStatusSocket(socket, true) <= 0) continue;
#ifdef MSG_NOSIGNAL
        constexpr int flags = MSG_NOSIGNAL;
#else
        constexpr int flags = 0;
#endif
        const auto count = ::send(socket, response.data() + sent,
            static_cast<int>(std::min<std::size_t>(response.size() - sent, 16384)), flags);
        if (count <= 0) return;
        sent += static_cast<std::size_t>(count);
    }
}

std::string BuildPublicCatalog() {
    namespace Catalog = Core::PublicApiCatalog;
    auto result = Catalog::Envelope();
    auto& entries = result["data"]["services"];
    auto& registry = Core::ExtensionRegistry::Instance();
    for (const auto& status : registry.BuildExtensionStatusSnapshot()) {
        if (!status.loaded || entries.size() >= Catalog::MaximumServices) continue;
        try {
            auto declaration = Catalog::Declaration(Catalog::ReadDescriptor(std::filesystem::u8path(status.descriptorPath)));
            const auto& health = status.healthStatus;
            const auto recognized = Catalog::IsOneOf(health, {"healthy", "degraded", "unhealthy", "unknown"});
            auto service = Catalog::RegisterDeclaration(std::move(declaration), status.id, status.name,
                status.version, recognized ? std::string_view(health) : "unknown", status.healthUpdatedAtUtc);
            if (!service.is_null()) entries.push_back(std::move(service));
        } catch (const Catalog::InvalidCatalog&) {
            // A malformed declaration cannot publish its metadata.
        } catch (const nlohmann::json::exception&) {
        }
    }
    return Catalog::Sanitize(result).dump();
}

std::string LocalStatusResponse(const std::string& request, int& status) {
    const auto lineEnd = request.find("\r\n");
    if (lineEnd == std::string::npos || lineEnd > 2048) {
        status = 400;
        return R"({"error":"bad_request"})";
    }
    const std::string requestLine = request.substr(0, lineEnd);
    if (requestLine.rfind("GET ", 0) != 0) {
        status = 405;
        return R"({"error":"method_not_allowed"})";
    }
    const auto pathEnd = requestLine.find(' ', 4);
    if (pathEnd == std::string::npos ||
        (requestLine.substr(pathEnd + 1) != "HTTP/1.1" && requestLine.substr(pathEnd + 1) != "HTTP/1.0")) {
        status = 400;
        return R"({"error":"bad_request"})";
    }
    const std::string path = requestLine.substr(4, pathEnd == std::string::npos ? std::string::npos : pathEnd - 4);
    if (path == "/catalog") {
        status = 200;
        return BuildPublicCatalog();
    }
    if (path == "/api/v1/health") {
        status = 200;
        return R"({"status":"ok","service":"celestianova-daemon"})";
    }
    if (path == "/api/v1/status") {
        status = 200;
        auto* statusProvider = dynamic_cast<Core::IStatusSnapshotProvider*>(
            Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("nexuscore"));
        if (statusProvider) return statusProvider->BuildDaemonStatusJson();
        return Core::StatusApiSurface::BuildExtensionsStatusJson();
    }
    if (path == "/api/v1/auth-status") {
        auto* provider = dynamic_cast<Core::IAuthenticationHealthProvider*>(
            Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("novaauthenticationproviderservice"));
        if (provider) {
            status = 200;
            return provider->BuildAuthenticationHealthJson();
        }
        status = 503;
        return R"({"service":"auth-api","status":"unknown","measured_at":null,"duration_ms":null,"components":{},"reporter":{"enabled":false,"fetch_succeeded":false,"observation":"not_measured","measured_at":null,"latency_ms":null}})";
    }
    if (path == "/api/v1/progress") {
        const auto progress = Core::ProgressTracker::Read();
        status = 200;
        return nlohmann::json{{"operationId", progress.operationId}, {"owner", progress.owner},
            {"phase", progress.phase}, {"percent", progress.percent}, {"active", progress.active}}.dump();
    }
    status = 404;
    return R"({"error":"not_found"})";
}

} // namespace

NovaAPIServiceModule::NovaAPIServiceModule() {
    GlobalRateLimiter_ = std::make_unique<Utils::RateLimiter>(10.0, 20.0); // Default 10 req/s
}

NovaAPIServiceModule::~NovaAPIServiceModule() {
    ShutdownModule();
}

void NovaAPIServiceModule::StartupModule() {
    if (StatusServerThread_.joinable()) return;
    NOVA_LOG("[NovaAPIService] StartupModule called. API Gateway ready.", LogType::Log);

    auto* contentForge = dynamic_cast<Core::IContentForge*>(
        Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("contentforge"));
    auto* frameworkOrchestrator = dynamic_cast<CoreFramework::ICoreFrameworkOrchestrator*>(
        Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("coreframeworkorchestrator"));

    // Application content is declared by ContentForge packs. NovaAPIService
    // must never fetch a hard-coded repository or mount a hard-coded host
    // path during service startup.
    if (contentForge) {
        NOVA_LOG("[NovaAPIService] Content is supplied by declared ContentForge packs.", LogType::Log);
    }

    if (frameworkOrchestrator) {
        CoreFramework::FrameworkConfigPayload payload;
        payload.frameworkName = "laravel";
        payload.contentForgeMountPath = "/var/www/html/nova-api";
        payload.requestedDatabaseType = "mariadb";
        
        auto envVars = frameworkOrchestrator->GenerateBaseEnvironment(payload);
        NOVA_LOG(("[NovaAPIService] Generated Base Environment for " + payload.frameworkName).c_str(), LogType::Log);
        
        std::string entrypoint = frameworkOrchestrator->GetDefaultEntrypoint(payload.frameworkName);
        NOVA_LOG(("[NovaAPIService] Expected Entrypoint: " + entrypoint).c_str(), LogType::Log);
    }

    // This belongs to the long-running daemon, not transient `celest`
    // invocations.  A helper process therefore cannot steal the daemon port.
    const char* enabled = std::getenv("CELESTIA_STATUS_API_ENABLED");
    StatusServerEnabled_.store(enabled && std::string(enabled) == "1");
    StatusServerFailed_.store(false);
    if (enabled && std::string(enabled) == "1") {
        StatusServerRunning_.store(true);
        try {
            StatusServerThread_ = std::thread(&NovaAPIServiceModule::RunLocalStatusServer, this);
        } catch (...) {
            StatusServerRunning_.store(false);
            StatusServerFailed_.store(true);
            NOVA_LOG("[NovaAPIService] Cannot start local status thread.", LogType::Error);
        }
    }
}

void NovaAPIServiceModule::ShutdownModule() {
    StatusServerRunning_.store(false);
    if (StatusServerThread_.joinable()) StatusServerThread_.join();
    NOVA_LOG("[NovaAPIService] ShutdownModule called.", LogType::Log);
}

int NovaAPIServiceModule::ResolveStatusPort() const {
    if (const char* configured = std::getenv("CELESTIA_STATUS_PORT"); configured && *configured) {
        try {
            const int port = std::stoi(configured);
            if (port > 0 && port <= 65535) return port;
        } catch (...) {}
    }
    return 9080;
}

void NovaAPIServiceModule::RunLocalStatusServer() {
#ifdef _WIN32
    WSADATA data{};
    if (::WSAStartup(MAKEWORD(2, 2), &data) != 0) {
        StatusServerFailed_.store(true);
        StatusServerRunning_.store(false);
        NOVA_LOG("[NovaAPIService] Cannot initialize local status sockets.", LogType::Error);
        return;
    }
    struct CleanupWinsock { ~CleanupWinsock() { ::WSACleanup(); } } cleanup;
#endif
    const ScopedStatusSocket listener(::socket(AF_INET, SOCK_STREAM, 0));
    const auto server = listener.Get();
    if (server == InvalidStatusSocket) {
        StatusServerFailed_.store(true);
        StatusServerRunning_.store(false);
        NOVA_LOG("[NovaAPIService] Cannot create local status HTTP socket.", LogType::Error);
        return;
    }
    int reuse = 1;
#ifdef _WIN32
    ::setsockopt(server, SOL_SOCKET, SO_EXCLUSIVEADDRUSE, reinterpret_cast<const char*>(&reuse), sizeof(reuse));
#else
    ::setsockopt(server, SOL_SOCKET, SO_REUSEADDR, &reuse, sizeof(reuse));
#endif
    sockaddr_in address{};
    address.sin_family = AF_INET;
    address.sin_port = htons(static_cast<uint16_t>(ResolveStatusPort()));
    address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (::bind(server, reinterpret_cast<sockaddr*>(&address), sizeof(address)) != 0 || ::listen(server, 16) != 0) {
        NOVA_LOG(("[NovaAPIService] Cannot bind local status HTTP surface on 127.0.0.1:" + std::to_string(ResolveStatusPort())).c_str(), LogType::Error);
        StatusServerFailed_.store(true);
        StatusServerRunning_.store(false);
        return;
    }
    StatusServerListening_.store(true);
    NOVA_LOG(("[NovaAPIService] Local status HTTP surface listening on 127.0.0.1:" + std::to_string(ResolveStatusPort())).c_str(), LogType::Log);
    while (StatusServerRunning_.load()) {
        const int selected = WaitForStatusSocket(server, false);
        if (selected < 0) {
            StatusServerFailed_.store(true);
            break;
        }
        if (selected == 0) continue;
        const ScopedStatusSocket connection(::accept(server, nullptr, nullptr));
        const auto client = connection.Get();
        if (client == InvalidStatusSocket) continue;
        BoundStatusSocketIo(client);
        int status = 400;
        const auto request = ReceiveStatusHeaders(client, StatusServerRunning_, status);
        if (!StatusServerRunning_.load()) break;
        std::string body;
        try {
            body = request.empty() ? nlohmann::json{{"error", status == 431 ? "headers_too_large" : status == 408 ? "request_timeout" : "bad_request"}}.dump()
                                   : LocalStatusResponse(request, status);
        } catch (...) {
            status = 500;
            body = R"({"error":"status_unavailable"})";
        }
        const char* reason = status == 200 ? "OK" : status == 404 ? "Not Found" : status == 405 ? "Method Not Allowed" :
            status == 408 ? "Request Timeout" : status == 431 ? "Request Header Fields Too Large" :
            status == 503 ? "Service Unavailable" :
            status == 500 ? "Internal Server Error" : "Bad Request";
        const std::string response = "HTTP/1.1 " + std::to_string(status) + " " + reason + "\r\n"
            "Content-Type: application/json\r\nCache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\nConnection: close\r\nContent-Length: " + std::to_string(body.size()) + "\r\n\r\n" + body;
        SendStatusResponse(client, response, StatusServerRunning_);
    }
    StatusServerListening_.store(false);
    StatusServerRunning_.store(false);
}

Core::NovaCapabilityDescriptor NovaAPIServiceModule::GetCapabilityDescriptor() const {
    Core::NovaCapabilityDescriptor descriptor;
    descriptor.providerId = "novaapiservice";
    descriptor.displayName = "NovaAPIService";
    descriptor.description = "Read-only loopback daemon status transport.";
    descriptor.serviceCapabilities = {"daemon.health.read", "daemon.status.read", "daemon.progress.read"};
    descriptor.healthEndpoints = {"/api/v1/health", "/api/v1/status", "/api/v1/progress", "/api/v1/auth-status"};
    return descriptor;
}

Core::NovaHealthSnapshot NovaAPIServiceModule::GetHealthSnapshot() const {
    Core::NovaHealthSnapshot health;
    const auto now = std::chrono::system_clock::to_time_t(std::chrono::system_clock::now());
    std::tm utc{};
#ifdef _WIN32
    gmtime_s(&utc, &now);
#else
    gmtime_r(&now, &utc);
#endif
    std::ostringstream measurementTime;
    measurementTime << std::put_time(&utc, "%Y-%m-%dT%H:%M:%SZ");
    health.updatedAtUtc = measurementTime.str();
    if (!StatusServerEnabled_.load()) {
        health.status = "unknown";
        health.summary = "Local status listener is disabled.";
    } else if (StatusServerFailed_.load()) {
        health.status = "degraded";
        health.summary = "Local status listener could not start or encountered a socket failure.";
    } else if (StatusServerListening_.load()) {
        health.status = "healthy";
        health.summary = "Read-only status listener is serving on loopback.";
    } else {
        health.status = "unknown";
        health.summary = "Local status listener is not listening.";
    }
    return health;
}

std::vector<Core::FExtensionCliArgDescriptor> NovaAPIServiceModule::GetCliArgDescriptors() const {
    std::vector<Core::FExtensionCliArgDescriptor> descriptors;
    
    Core::FExtensionCliArgDescriptor rateArg;
    rateArg.Flag = "api-rate-limit";
    rateArg.Description = "Global API rate limit (requests per second).";
    rateArg.RequiresValue = true;
    descriptors.push_back(std::move(rateArg));

    Core::FExtensionCliArgDescriptor burstArg;
    burstArg.Flag = "api-burst-limit";
    burstArg.Description = "Global API burst limit (max concurrent tokens).";
    burstArg.RequiresValue = true;
    descriptors.push_back(std::move(burstArg));

    return descriptors;
}

void NovaAPIServiceModule::ApplyCliArgs(const std::vector<Core::FExtensionCliArg>& args) {
    double rate = 10.0;
    double burst = 20.0;
    bool bUpdated = false;

    for (const auto& arg : args) {
        if (arg.Flag == "api-rate-limit") {
            try {
                rate = std::stod(arg.Value);
                bUpdated = true;
            } catch (...) {
                NOVA_LOG(("[NovaAPIService] Invalid rate limit value: " + arg.Value).c_str(), LogType::Error);
            }
        } else if (arg.Flag == "api-burst-limit") {
            try {
                burst = std::stod(arg.Value);
                bUpdated = true;
            } catch (...) {
                NOVA_LOG(("[NovaAPIService] Invalid burst limit value: " + arg.Value).c_str(), LogType::Error);
            }
        }
    }

    if (bUpdated) {
        NOVA_LOG(("[NovaAPIService] Rate limiting configured via CLI: Rate=" + std::to_string(rate) + ", Burst=" + std::to_string(burst)).c_str(), LogType::Log);
        GlobalRateLimiter_->SetRate(rate, burst);
    }
}
