#include "NovaAuthenticationProviderService.h"
#include "AuthHealthMonitor.h"
#include "ProviderPlacement.h"
#include "Core/ExtensionRegistry.h"
#include "Core/NovaLog.h"
#include "KeyForgeDeploymentContracts.h"
#include <cstdlib>
#include <stdexcept>

namespace {

std::string ProviderEnvironment(const char* name, const std::string& fallback = {}) {
    const auto* value = std::getenv(name);
    return value ? value : fallback;
}

AuthenticationProviders::RegistryFetch ProviderRegistry(const std::string& authBase) {
    const bool localTest = ProviderEnvironment("CELESTIA_LOCAL_INTEGRATION") == "1" &&
        ProviderEnvironment("CELESTIA_LOCAL_TEST_MODE") == "1";
    const auto origin = ProviderEnvironment("CELESTIA_PROVIDER_AUTH_REGISTRY_ORIGIN", localTest ? authBase : "");
    if ((origin.rfind("https://", 0) != 0 && !(localTest && origin == authBase && origin.rfind("http://", 0) == 0)) ||
        origin.size() > 270 || origin.find_first_of("/?#@", origin.find("://") + 3) != std::string::npos ||
        origin.find_first_of("\r\n") != std::string::npos) {
        return {};
    }

    const auto application = ProviderEnvironment("CELESTIA_PROVIDER_REGISTRY_OAUTH_APPLICATION",
        "celestianova-local-registry");
    const auto server = ProviderEnvironment("CELESTIA_PROVIDER_REGISTRY_OAUTH_AUTHORITY", "auth-api-local");
    return [origin, application, server](AuthenticationProviders::RegistryCompletion complete) {
        auto* broker = dynamic_cast<KeyForge::IDeploymentSecretBroker*>(
            Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("keyforge"));
        if (!broker) {
            complete(std::nullopt);
            return;
        }
        KeyForge::OAuthAuthenticatedRequest request;
        request.application = {"novaauthenticationproviderservice", application, server,
            {"mesh.registry.read"}, {"celestianova"}, 600};
        request.tokenEndpoint = origin + "/api/v1/oauth/token";
        request.resourceUrl = origin + "/api/v1/celestia-instances";
        request.timeoutMs = 2000;
        request.maxResponseBytes = 65536;
        if (!broker->DispatchOAuthAuthenticatedRequest(request, [complete](KeyForge::OAuthAuthenticatedResponse reply) {
            if (reply.accepted && reply.statusCode == 200) complete(std::move(reply.body));
            else complete(std::nullopt);
        })) complete(std::nullopt);
    };
}

} // namespace

NovaAuthenticationProviderServiceModule::NovaAuthenticationProviderServiceModule() = default;
NovaAuthenticationProviderServiceModule::~NovaAuthenticationProviderServiceModule() { ShutdownModule(); }

void NovaAuthenticationProviderServiceModule::StartupModule() {
    if (Monitor_) return;
    const auto* local = std::getenv("CELESTIA_LOCAL_INTEGRATION");
    const auto* test = std::getenv("CELESTIA_LOCAL_TEST_MODE");
    const auto* configuredBase = std::getenv("CELESTIA_AUTH_API_BASE_URL");
    const std::string base = configuredBase ? configuredBase : "";
    const bool enabled = local && std::string(local) == "1" && test && std::string(test) == "1" &&
        AuthenticationHealth::IsLocalBase(base);
    const AuthenticationHealth::Monitor::Fetch fetch = [base](AuthenticationHealth::Monitor::Completion complete) {
        try {
            auto* broker = dynamic_cast<KeyForge::IDeploymentSecretBroker*>(
                Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("keyforge"));
            if (!broker) { complete(false, 0, {}); return; }
            KeyForge::OAuthAuthenticatedRequest request;
            request.application = {"novaauthenticationproviderservice", "celestianova-local-auth-health", "auth-api-local",
                {"service.health.read"}, {"celestianova"}, 600};
            request.tokenEndpoint = base + "/api/v1/oauth/token";
            request.resourceUrl = base + "/api/v1/service-health";
            request.method = "GET";
            request.timeoutMs = 10000;
            request.maxResponseBytes = 65536;
            if (!broker->DispatchOAuthAuthenticatedRequest(request, [complete](KeyForge::OAuthAuthenticatedResponse response) {
                complete(response.accepted, response.statusCode, std::move(response.body));
            })) complete(false, 0, {});
        } catch (...) { complete(false, 0, {}); }
    };
    Monitor_ = std::make_unique<AuthenticationHealth::Monitor>(fetch, enabled);
    NOVA_LOG("[NovaAuthenticationProviderService] Protected Auth API health monitor initialized.", LogType::Log);

    try {
        Placement_ = AuthenticationProviders::StartPlacement(ProviderRegistry(base));
        if (Placement_) NOVA_LOG("[NovaAuthenticationProviderService] Private provider placement listener initialized.",
            LogType::Log);
    } catch (const std::exception&) {
        NOVA_LOG("[NovaAuthenticationProviderService] Private provider placement configuration or listener failed.",
            LogType::Warning);
    }
}

void NovaAuthenticationProviderServiceModule::ShutdownModule() {
    Placement_.reset();
    if (Monitor_) Monitor_->Stop();
}

std::string NovaAuthenticationProviderServiceModule::BuildAuthenticationHealthJson() const {
    if (Monitor_) return Monitor_->Report().dump();
    auto report = AuthenticationHealth::EmptySnapshot();
    report["reporter"] = {{"enabled", false}, {"in_flight", false}, {"fetch_succeeded", false},
        {"observation", "not_measured"}, {"measured_at", nullptr}, {"latency_ms", nullptr},
        {"http_status", 0}, {"interval_seconds", 30}, {"stale_after_seconds", 90}, {"age_seconds", nullptr}};
    return report.dump();
}

Core::NovaCapabilityDescriptor NovaAuthenticationProviderServiceModule::GetCapabilityDescriptor() const {
    Core::NovaCapabilityDescriptor descriptor;
    descriptor.providerId = "novaauthenticationproviderservice";
    descriptor.displayName = "Auth API health monitor";
    descriptor.description = "Protected, read-only component health collection through KeyForge.";
    descriptor.serviceCapabilities = {"authapi.health.read"};
    descriptor.healthEndpoints = {"/api/v1/auth-status"};
    return descriptor;
}

Core::NovaHealthSnapshot NovaAuthenticationProviderServiceModule::GetHealthSnapshot() const {
    const auto report = nlohmann::json::parse(BuildAuthenticationHealthJson());
    Core::NovaHealthSnapshot health;
    health.status = report.at("status").get<std::string>();
    const auto& measured = report.at("reporter").at("measured_at");
    if (measured.is_string()) health.updatedAtUtc = measured.get<std::string>();
    health.summary = health.status == "healthy" ? "Protected Auth API component probes are healthy." :
        "Auth API health has unavailable, degraded, failed or stale component observations.";
    return health;
}
