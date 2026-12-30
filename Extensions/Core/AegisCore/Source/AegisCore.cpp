#include "AegisCore.h"
#include "NetworkDashboard.h"
#include "InfrastructureDashboard.h"
#include "NovaIdBrowser.h"

#include "Core/ExtensionRegistry.h"
#include "Core/NovaLog.h"
#include "ExtensionSpecific/ICanvasLiveFieldProvider.h"
#include "ExtensionSpecific/IPkceChallengeProvider.h"
#include "ExtensionSpecific/IOperatorCredentialVault.h"
#include "ExtensionSpecific/NetworkCatalog.h"
#include "ExtensionSpecific/IMeshOperator.h"
#include "Utils/NetworkDashboardOrigin.h"
#include "../../Agents/HTTPAgent/Source/IHTTPAgent.h"
#include <algorithm>
#include <functional>
#include <json.hpp>
#include <cstdlib>
#include <memory>
#include <sstream>
#include "Utils/ConsoleStyle.h"
#include <ftxui/component/component.hpp>
#include <ftxui/dom/elements.hpp>

namespace AegisDashboard {
ftxui::Component BuildMeshControls(const Core::IAegisOperatorSession& session);
ftxui::Component BuildView(const Core::IAegisOperatorSession& session);
}

namespace {
class LoginView final : public ftxui::ComponentBase {
public:
    LoginView(ftxui::Component actions, std::function<ftxui::Element()> render, std::function<void()> close)
        : Render_(std::move(render)), Close_(std::move(close)) {
        Add(std::move(actions));
    }
    ~LoginView() override { Close_(); }

private:
    ftxui::Element OnRender() override { return Render_(); }
    std::function<ftxui::Element()> Render_;
    std::function<void()> Close_;
};

IExtensionInterface* MeshExtension() {
    return Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("meshcore");
}

void MeshRegistryAction(const char* action) {
    if (auto* provider = dynamic_cast<Core::IMenuActionProvider*>(MeshExtension())) {
        provider->OnMenuAction({"meshcore_registry", action, {}});
    }
}

bool IsLocalTestMode() {
    const auto* client = std::getenv("CELESTIA_LOCAL_UI_CLIENT");
    if (client && std::string_view(client) == "1") return false;
    const auto* value = std::getenv("CELESTIA_LOCAL_TEST_MODE");
    return value && std::string_view(value) == "1";
}

Core::IHTTPAgent* LoginTransport() {
    return dynamic_cast<Core::IHTTPAgent*>(
        Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("httpagent"));
}

Core::IOperatorCredentialVault* OperatorVault() {
    return dynamic_cast<Core::IOperatorCredentialVault*>(
        Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("keyforge"));
}

std::int64_t CurrentEpoch() {
    return std::chrono::duration_cast<std::chrono::seconds>(
        std::chrono::system_clock::now().time_since_epoch()).count();
}
} // namespace

AegisCoreModule::AegisCoreModule() = default;
AegisCoreModule::~AegisCoreModule() = default;

void AegisCoreModule::StartupModule() { NOVA_LOG("[AegisCore] StartupModule called", LogType::Log); }
void AegisCoreModule::ShutdownModule() {
    Logout();
    NOVA_LOG("[AegisCore] ShutdownModule called", LogType::Log);
}

static bool CatalogMatches(const std::string& id, const std::string& origin) {
    try {
        for (const auto& network : Core::LoadNetworkCatalog()) {
            if (network.id == id) return network.gateway == origin && AegisLogin::IsTrustedOrigin(origin, false);
        }
    } catch (...) {}
    return false;
}

void AegisCoreModule::RestoreSavedOperatorSession() const {
    std::lock_guard<std::mutex> lock(SessionMutex_);
    if (CheckedSavedSession_ || Session_.phase != AegisLogin::Phase::SignedOut) return;
    try {
        auto* vault = OperatorVault();
        if (!vault) return;
        CheckedSavedSession_ = true;
        const auto saved = vault->ReadOperatorSession();
        if (!saved || saved->size() > 16384) return;
        const auto payload = AegisDashboard::ParseJson(*saved);
        if (!payload.is_object() || payload.value("schema_version", 0) != 2 || !payload.value("remember", false)) return;
        const auto id = payload.value("network", std::string{});
        const auto origin = payload.value("origin", std::string{});
        if (!id.empty() && !CatalogMatches(id, origin)) {
            vault->ClearOperatorSession();
            return;
        }
        RememberLogin_ = true;
        if (id.empty()) return;
        SelectedId_ = id;
        SelectedOrigin_ = origin;
        const auto expires = payload.value("expires_at", std::int64_t{0});
        const auto now = CurrentEpoch();
        const auto token = payload.value("token", std::string{});
        if (expires <= now || expires > now + 300 || !AegisDashboard::IsAccountAccessToken(token)) {
            if (!token.empty()) SaveSessionLocked();
            return;
        }
        Session_.gatewayOrigin = origin;
        Session_.accessToken = token;
        Session_.expiry = std::chrono::steady_clock::now() + std::chrono::seconds(expires - now);
        Session_.phase = AegisLogin::Phase::Connected;
        ++SessionGeneration_;
        // Restoring a bearer does not restore authority. Validate it on the next access.
    } catch (...) {
        // A damaged or unavailable local vault must leave sign-in available.
    }
}

bool AegisCoreModule::SaveSessionLocked() const {
    try {
        auto* vault = OperatorVault();
        if (!vault) return false;
        nlohmann::json data{{"schema_version", 2}, {"remember", true}};
        const auto now = std::chrono::steady_clock::now();
        if (!SelectedId_.empty()) {
            if (!CatalogMatches(SelectedId_, SelectedOrigin_)) return false;
            data["network"] = SelectedId_;
            data["origin"] = SelectedOrigin_;
            if (Session_.phase == AegisLogin::Phase::Connected && Session_.gatewayOrigin == SelectedOrigin_ &&
                AdminUntil_ > now && Session_.expiry > now) {
                data["token"] = Session_.accessToken;
                data["expires_at"] = CurrentEpoch() +
                    std::chrono::duration_cast<std::chrono::seconds>(Session_.expiry - now).count();
            }
        }
        return vault->SaveOperatorSession(data.dump());
    } catch (...) { return false; }
}

bool AegisCoreModule::SetRememberLogin(bool enabled) {
    RestoreSavedOperatorSession();
    std::lock_guard<std::mutex> lock(SessionMutex_);
    CheckedSavedSession_ = true;
    VaultStatus_.clear();
    RememberLogin_ = false;
    if (!enabled) {
        try {
            if (auto* vault = OperatorVault()) vault->ClearOperatorSession();
            return true;
        } catch (...) {
            VaultStatus_ = "Check your credential vault. The previous session could not be removed.";
            return false;
        }
    }
    RememberLogin_ = SaveSessionLocked();
    if (!RememberLogin_) VaultStatus_ = "Secure storage unavailable. This session stays in memory.";
    return RememberLogin_;
}

bool AegisCoreModule::SelectNetwork(const std::string& id, const std::string& gateway, bool remember) {
    if (!CatalogMatches(id, gateway)) return false;
    Logout(true);
    {
        std::lock_guard<std::mutex> lock(SessionMutex_);
        SelectedId_ = id;
        SelectedOrigin_ = gateway;
    }
    SetRememberLogin(remember);
    StartLogin();
    std::lock_guard<std::mutex> lock(SessionMutex_);
    return Session_.phase == AegisLogin::Phase::Starting;
}

bool AegisCoreModule::RememberLoginEnabled() const {
    RestoreSavedOperatorSession();
    std::lock_guard<std::mutex> lock(SessionMutex_);
    return RememberLogin_;
}

std::string AegisCoreModule::NetworkId() const {
    RestoreSavedOperatorSession();
    std::lock_guard<std::mutex> lock(SessionMutex_);
    return SelectedId_;
}

std::string AegisCoreModule::GatewayOrigin() const {
    RestoreSavedOperatorSession();
    std::lock_guard<std::mutex> lock(SessionMutex_);
    return SelectedOrigin_;
}

void AegisCoreModule::DisconnectNetwork() { Logout(true); }

bool AegisCoreModule::IsNetworkAdmin() const { return OperatorSessionGeneration() != 0; }

std::string AegisCoreModule::NetworkStatus() const {
    RestoreSavedOperatorSession();
    std::lock_guard<std::mutex> lock(SessionMutex_);
    using AegisLogin::Phase;
    switch (Session_.phase) {
    case Phase::Starting: return "Preparing Nova ID sign-in.";
    case Phase::AwaitingApproval: return "Waiting for browser approval.";
    case Phase::Connected:
        if (Session_.expiry <= std::chrono::steady_clock::now()) return "Session expired. Sign in again.";
        if (AdminAccessLocked()) return VaultStatus_.empty() ? "Network administrator verified." : VaultStatus_;
        return Session_.message.empty() ? "Checking network administrator access." : Session_.message;
    case Phase::LocalSession: return "Local test session. Network management requires Nova ID.";
    case Phase::Expired: return "Session expired. Sign in again.";
    case Phase::Failed: return Session_.message;
    default: return VaultStatus_.empty() ? "Disconnected." : VaultStatus_;
    }
}

// SessionMutex_ protects both the credential and its pending verification.
// HTTPAgent owns the work, so rendering and network changes never wait for I/O.
bool AegisCoreModule::AdminAccessLocked() const {
    using namespace std::chrono;
    const auto now = steady_clock::now();
    if (Session_.phase != AegisLogin::Phase::Connected || now >= Session_.expiry ||
        SelectedId_.empty() || Session_.gatewayOrigin != SelectedOrigin_) return false;
    try {
        if (AdminOperation_.valid()) {
            if (AdminOperation_.wait_for(seconds(0)) != std::future_status::ready) return now < AdminUntil_;
            const auto response = AdminOperation_.get();
            const bool verified = now - CheckStarted_ < seconds(5) &&
                AegisDashboard::VerifiedNetworkAdmin(response, Session_.accessToken);
            NextCheck_ = now + seconds(10);
            if (!verified) {
                if (AdminUntil_ != steady_clock::time_point{}) ++SessionGeneration_;
                AdminUntil_ = {};
                Session_.message = response.statusCode == 200 || response.statusCode == 403
                    ? "The Network Administrator role is required."
                    : "Unable to verify this session. Check the connection or sign in again.";
                return false;
            }
            const bool newlyVerified = AdminUntil_ <= now;
            AdminUntil_ = (std::min)(Session_.expiry, now + seconds(15));
            Session_.message.clear();
            if (newlyVerified) {
                ++SessionGeneration_;
                if (RememberLogin_ && !SaveSessionLocked()) {
                    RememberLogin_ = false;
                    VaultStatus_ = "Secure storage unavailable. This session stays in memory.";
                }
            }
        }
        if (now >= NextCheck_) {
            NextCheck_ = now + seconds(10);
            if (!CatalogMatches(SelectedId_, SelectedOrigin_)) {
                AdminUntil_ = {};
                Session_.message = "The selected network changed. Please reconnect.";
                return false;
            }
            auto* transport = LoginTransport();
            if (!transport) {
                AdminUntil_ = {};
                Session_.message = "The sign-in transport is unavailable.";
                return false;
            }
            Core::SecureHttpsRequest request;
            request.method = "POST";
            request.url = SelectedOrigin_ + "/api/auth/v1/authentication/validate";
            request.body = "{}";
            request.maxResponseBytes = AegisDashboard::ResponseLimit;
            request.timeoutMs = 4000;
            request.headers = {{"Accept", "application/json"}, {"Content-Type", "application/json"},
                {AegisDashboard::OperationHeader, "authentication.validate"}, {"Authorization", "Bearer " + Session_.accessToken}};
            CheckStarted_ = now;
            AdminOperation_ = transport->DispatchSecureHttpsFuture(request);
            if (!AdminOperation_.valid()) {
                AdminUntil_ = {};
                Session_.message = "Administrator verification unavailable. Check the connection.";
                return false;
            }
        }
        return now < AdminUntil_;
    } catch (...) {
        AdminUntil_ = {};
        NextCheck_ = now + seconds(10);
        Session_.message = "Network administrator verification failed.";
        return false;
    }
}

void AegisCoreModule::StartLogin() {
    std::lock_guard<std::mutex> lock(SessionMutex_);
    if (Session_.phase == AegisLogin::Phase::Starting || Session_.phase == AegisLogin::Phase::AwaitingApproval) return;
    ResetLogin(AegisLogin::Phase::SignedOut);
    try {
        if (SelectedId_.empty()) {
            const auto configured = Core::NetworkDashboardOrigin();
            for (const auto& network : Core::LoadNetworkCatalog()) {
                if (configured.empty() ? network.id == "epic-nova" : network.gateway == configured) {
                    SelectedId_ = network.id;
                    SelectedOrigin_ = network.gateway;
                    break;
                }
            }
        }
        if (!CatalogMatches(SelectedId_, SelectedOrigin_)) {
            FailLogin("Select an approved HTTPS Gateway from Connect to network.");
            return;
        }
        Session_.gatewayOrigin = SelectedOrigin_;
        const auto* configuredPortal = std::getenv("CELESTIA_NOVA_ID_PORTAL_ORIGIN");
        Session_.portalOrigin = AegisLogin::ApprovalOrigin(SelectedId_, Session_.gatewayOrigin,
            configuredPortal ? configuredPortal : "");
        // The local dev portal has a separate browser-only listener. The device
        // grant, credential exchange and protected calls still require HTTPS.
        Session_.allowLoopbackApproval = SelectedId_ == "local-dev" &&
            Session_.portalOrigin == AegisLogin::LocalApprovalOrigin;
        if (!AegisLogin::IsTrustedOrigin(Session_.portalOrigin, Session_.allowLoopbackApproval)) {
            FailLogin("Configure CELESTIA_NOVA_ID_PORTAL_ORIGIN with the trusted browser approval origin.");
            return;
        }
        auto& extensions = Core::ExtensionRegistry::Instance();
        // TerminalAgent already depends on AegisCore. Resolve the device
        // transport after Aegis has started to preserve that loading order.
        if (!extensions.IsExtensionLoaded("httpagent")) extensions.LoadExtensionById("httpagent");
        if (!extensions.IsExtensionLoaded("keyforge")) extensions.LoadExtensionById("keyforge");
        auto* transport = LoginTransport();
        auto* proofs = dynamic_cast<Core::IPkceChallengeProvider*>(
            extensions.GetLoadedExtensionInstance("keyforge"));
        auto proof = proofs ? proofs->GeneratePkceChallenge() : std::nullopt;
        if (!transport || !proof) {
            FailLogin("The native sign-in transport or KeyForge is unavailable.");
            return;
        }
        Session_.pkce.emplace(AegisLogin::Pkce{std::move(proof->verifier), std::move(proof->challenge)});
        const auto request = AegisLogin::BuildDeviceAuthorizationRequest(
            Session_.gatewayOrigin, *Session_.pkce, false);
        if (!request) {
            FailLogin("Could not prepare a valid Nova ID request.");
            return;
        }
        Session_.phase = AegisLogin::Phase::Starting;
        LoginOperation_ = transport->DispatchSecureHttpsFuture(*request);
        if (!LoginOperation_.valid()) FailLogin("Sign-in could not be queued. Try again.");
    } catch (...) {
        FailLogin("Could not start network sign-in. Try again.");
    }
}

bool AegisCoreModule::ApproveLocalBypass(const Core::CanvasMenuActionRequest& request, std::string& outError) {
    if (!IsLocalTestMode() || !NetworkId().empty()) {
        outError = "Local sign-in is available only in a disconnected test environment.";
        return false;
    }
    const auto read = [&request](const char* key) {
        const auto found = request.ContextValues.find(key);
        std::string value = found == request.ContextValues.end() ? std::string{} : found->second;
        const auto first = value.find_first_not_of(" \t\r\n");
        const auto last = value.find_last_not_of(" \t\r\n");
        return first == std::string::npos ? std::string{} : value.substr(first, last - first + 1);
    };
    const auto baseUrl = read("authApiUrl");
    const auto identity = read("authenticatableIdentifier");
    const auto provider = read("providerIdentifier").empty() ? "com.epicnova.authentication_provider.local-bypass" : read("providerIdentifier");
    if (!Core::NetworkOriginAllowed(baseUrl, true) &&
        !(baseUrl.rfind("http://", 0) == 0 && AegisLogin::IsTrustedOrigin(baseUrl, true))) {
        outError = "Configure a loopback test Auth API address first.";
        return false;
    }
    if (identity.empty() || identity.find_first_not_of("0123456789abcdefABCDEF-") != std::string::npos) { outError = "Local Admin Identifier must be the UUID printed by nova:local-admin."; return false; }
    if (provider.find_first_not_of("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-") != std::string::npos) { outError = "Authentication Provider contains unsupported characters."; return false; }
    std::uint64_t generation;
    {
        std::lock_guard<std::mutex> lock(SessionMutex_);
        if (Session_.phase == AegisLogin::Phase::Starting || Session_.phase == AegisLogin::Phase::AwaitingApproval) {
            outError = "Cancel network sign-in before starting a local test session.";
            return false;
        }
        generation = SessionGeneration_;
    }
    auto* http = dynamic_cast<Core::IHTTPAgent*>(Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("httpagent"));
    if (!http) { outError = "HTTPAgent is unavailable."; return false; }
    try {
        const auto login = http->Post(baseUrl + "/api/v1/authentication/login", nlohmann::json{{"authenticatable_identifier", identity}, {"provider_identifier", provider}, {"input", "local"}, {"login_bypass", true}}.dump(), {{"Content-Type", "application/json"}, {"Accept", "application/json"}});
        const auto token = nlohmann::json::parse(login).value("access_token", "");
        if (token.empty() || token.find_first_of(" \t\r\n\"'`|&;<>") != std::string::npos) { outError = "The local provider did not return a valid access token."; return false; }
        std::lock_guard<std::mutex> lock(SessionMutex_);
        if (generation != SessionGeneration_) { outError = "The login session changed. Try again."; return false; }
        ResetLogin(AegisLogin::Phase::SignedOut);
        Session_.accessToken = token;
        Session_.phase = AegisLogin::Phase::LocalSession;
        return true;
    } catch (...) { outError = "The local authentication provider returned invalid data."; return false; }
}

void AegisCoreModule::AdvanceLogin() {
    using AegisLogin::DeviceTokenStatus;
    using AegisLogin::Phase;
    std::lock_guard<std::mutex> lock(SessionMutex_);
    const auto now = std::chrono::steady_clock::now();
    if ((Session_.timing && Session_.timing->Expired(now)) ||
        (Session_.phase == Phase::Connected && Session_.expiry <= now)) {
        ResetLogin(Phase::Expired);
        return;
    }
    try {
        if ((Session_.phase == Phase::Starting || Session_.phase == Phase::AwaitingApproval) &&
            !CatalogMatches(SelectedId_, SelectedOrigin_)) {
            FailLogin("The selected network changed. Please reconnect.");
            return;
        }
        if (LoginOperation_.valid()) {
            if (LoginOperation_.wait_for(std::chrono::seconds(0)) != std::future_status::ready) return;
            const auto response = LoginOperation_.get();
            if (Session_.phase == Phase::Starting) {
                const auto approval = AegisLogin::ParseDeviceAuthorization(
                    response, Session_.portalOrigin, Session_.allowLoopbackApproval);
                if (!approval) {
                    FailLogin("The Gateway did not return a valid approval request for the configured Portal.");
                    return;
                }
                Session_.timing = AegisLogin::DeviceTiming::Start(now, approval->expiresInSeconds, approval->intervalSeconds);
                if (!Session_.timing) {
                    FailLogin("The Gateway did not return a valid sign-in deadline.");
                    return;
                }
                // The first held request can begin as soon as the code is
                // visible. An older server can still return slow_down.
                Session_.timing->nextPoll = now;
                Session_.deviceCode = approval->deviceCode;
                Session_.userCode = approval->userCode;
                Session_.verificationUri = approval->verificationUri;
                Session_.phase = Phase::AwaitingApproval;
                return;
            }
            if (Session_.phase != Phase::AwaitingApproval || !Session_.timing) return;
            auto result = AegisLogin::ParseDeviceToken(response);
            switch (result.status) {
                case DeviceTokenStatus::Granted: {
                    if (!AegisDashboard::IsAccountAccessToken(result.accessToken) ||
                        result.expiresInSeconds == 0 || result.expiresInSeconds > 300) {
                        FailLogin("Nova ID did not issue a native operator Account credential.");
                        return;
                    }
                    auto gateway = std::move(Session_.gatewayOrigin);
                    ResetLogin(Phase::Connected);
                    Session_.gatewayOrigin = std::move(gateway);
                    Session_.accessToken = std::move(result.accessToken);
                    Session_.expiry = now + std::chrono::seconds(result.expiresInSeconds);
                    AdminAccessLocked();
                    return;
                }
                case DeviceTokenStatus::Pending:
                    Session_.message.clear();
                    return;
                case DeviceTokenStatus::SlowDown:
                    Session_.timing->BackOff(now, true);
                    return;
                case DeviceTokenStatus::TransportError:
                    Session_.message = "The Gateway is temporarily unavailable. Retrying before the code expires.";
                    Session_.timing->BackOff(now, false);
                    return;
                case DeviceTokenStatus::Denied:
                    FailLogin("The sign-in request was denied.");
                    return;
                case DeviceTokenStatus::Expired:
                    ResetLogin(Phase::Expired);
                    return;
                case DeviceTokenStatus::Invalid:
                    FailLogin("Could not complete Nova ID sign-in. Start a new request.");
                    return;
            }
        }
        if (!Session_.timing || !Session_.timing->CanPoll(now) || !Session_.pkce) return;
        auto* transport = LoginTransport();
        const auto request = AegisLogin::BuildDeviceTokenRequest(
            Session_.gatewayOrigin, Session_.deviceCode, *Session_.pkce, false);
        if (!transport || !request) {
            FailLogin("The native sign-in transport is unavailable.");
            return;
        }
        Session_.timing->nextPoll = now + Session_.timing->interval;
        LoginOperation_ = transport->DispatchSecureHttpsFuture(*request);
        if (!LoginOperation_.valid()) FailLogin("Approval could not be checked. Start a new sign-in.");
    } catch (...) {
        FailLogin("Could not check device approval. Start a new sign-in.");
    }
}

// Called with SessionMutex_ held. HTTPAgent owns the queued transport work,
// so dropping the future neither blocks the UI nor invokes unloaded Aegis code.
void AegisCoreModule::ResetLogin(AegisLogin::Phase phase) {
    LoginOperation_ = {};
    AdminOperation_ = {};
    AdminUntil_ = NextCheck_ = CheckStarted_ = {};
    Session_ = {};
    Session_.phase = phase;
    ++SessionGeneration_;
}

void AegisCoreModule::FailLogin(std::string message) {
    ResetLogin(AegisLogin::Phase::Failed);
    Session_.message = std::move(message);
}

void AegisCoreModule::CancelPendingLogin() {
    std::lock_guard<std::mutex> lock(SessionMutex_);
    if (Session_.phase != AegisLogin::Phase::Starting && Session_.phase != AegisLogin::Phase::AwaitingApproval) return;
    ResetLogin(AegisLogin::Phase::SignedOut);
}

void AegisCoreModule::OpenApprovalBrowser() {
    std::string url;
    std::uint64_t generation;
    {
        std::lock_guard<std::mutex> lock(SessionMutex_);
        if (Session_.phase != AegisLogin::Phase::AwaitingApproval || !Session_.timing ||
            Session_.timing->Expired(std::chrono::steady_clock::now()) ||
            !CatalogMatches(SelectedId_, SelectedOrigin_)) return;
        generation = SessionGeneration_;
        url = Session_.verificationUri;
    }
    if (AegisNativeLogin::OpenBrowser(url)) return;
    std::lock_guard<std::mutex> lock(SessionMutex_);
    if (SessionGeneration_ == generation) Session_.message = "Could not open a browser. Open the address shown below.";
}

void AegisCoreModule::Logout(bool revoke) {
    Core::SecureHttpsRequest request;
    {
        std::lock_guard<std::mutex> lock(SessionMutex_);
        if (revoke && Session_.phase == AegisLogin::Phase::Connected && !Session_.gatewayOrigin.empty() &&
            Session_.expiry > std::chrono::steady_clock::now() && CatalogMatches(SelectedId_, Session_.gatewayOrigin)) {
            request.url = Session_.gatewayOrigin + "/api/auth/v1/authentication/logout";
            request.method = "POST";
            request.timeoutMs = 4000;
            request.maxResponseBytes = 4096;
            request.headers["Accept"] = "application/json";
            request.headers[AegisDashboard::OperationHeader] = "authentication.logout";
            request.headers["Authorization"] = "Bearer " + Session_.accessToken;
        }
        ResetLogin(AegisLogin::Phase::SignedOut);
        SelectedId_.clear();
        SelectedOrigin_.clear();
        RememberLogin_ = false;
        VaultStatus_.clear();
        if (revoke) {
            CheckedSavedSession_ = true;
            try {
                if (auto* vault = OperatorVault()) vault->ClearOperatorSession();
            } catch (...) {}
        }
    }
    if (!request.url.empty()) {
        try {
            if (auto* transport = LoginTransport()) transport->DispatchSecureHttpsFuture(request);
        } catch (...) {
            // Local sign-out already cleared the credential. The short server
            // lifetime still applies when its revocation endpoint is offline.
        }
    }
}

std::uint64_t AegisCoreModule::OperatorSessionGeneration() const {
    RestoreSavedOperatorSession();
    std::lock_guard<std::mutex> lock(SessionMutex_);
    return AdminAccessLocked() ? SessionGeneration_ : 0;
}

bool AegisCoreModule::AuthorizeOperatorRequest(const std::string& origin, Core::SecureHttpsRequest& request,
                                              std::uint64_t& generation) const {
    generation = 0;
    std::lock_guard<std::mutex> lock(SessionMutex_);
    if (origin.empty() || Session_.gatewayOrigin != origin || !AdminAccessLocked() ||
        !CatalogMatches(SelectedId_, origin)) {
        return false;
    }
    const bool mesh = request.url == origin + Core::MeshControlPath && request.method == "POST" &&
        AegisDashboard::Infrastructure::IsControlBody(request.body);
    if (!mesh && !AegisDashboard::IsOperatorRoute(origin, request.url)) return false;
    request.headers["Authorization"] = "Bearer " + Session_.accessToken;
    generation = SessionGeneration_;
    return true;
}

ftxui::Component AegisCoreModule::BuildLoginView() {
    using AegisLogin::Phase;
    using namespace ftxui;
    RestoreSavedOperatorSession();

    const auto pending = [this] {
        std::lock_guard<std::mutex> lock(SessionMutex_);
        return Session_.phase == Phase::Starting || Session_.phase == Phase::AwaitingApproval;
    };
    const auto signedIn = [this] {
        std::lock_guard<std::mutex> lock(SessionMutex_);
        return !Session_.accessToken.empty();
    };
    const auto canOpenBrowser = [this] {
        std::lock_guard<std::mutex> lock(SessionMutex_);
        return Session_.phase == Phase::AwaitingApproval;
    };
    const auto operatorSession = [this] { return OperatorSessionGeneration() != 0; };
    const auto registryAction = [operatorSession](const char* action) {
        if (operatorSession()) MeshRegistryAction(action);
    };
    const auto signInButtons = Container::Horizontal({
        Maybe(Button("Sign in with Nova ID", [this] { StartLogin(); }, Utils::ConsoleStyle::Action()), [pending, signedIn] { return !pending() && !signedIn(); }),
        Maybe(Button("Open Nova ID in browser", [this] { OpenApprovalBrowser(); }, Utils::ConsoleStyle::Action()), canOpenBrowser),
        Maybe(Button("Cancel sign-in", [this] { CancelPendingLogin(); }, Utils::ConsoleStyle::Action()), pending),
        Maybe(Button("Sign out", [this] { Logout(true); }, Utils::ConsoleStyle::Action(true)), signedIn),
    });
    const auto meshButtons = Container::Horizontal({
        Maybe(Button("Refresh Mesh nodes", [registryAction] { registryAction("meshcore.registry.refresh"); }, Utils::ConsoleStyle::Action()), operatorSession),
        Maybe(Button("Previous", [registryAction] { registryAction("meshcore.registry.previous"); }, Utils::ConsoleStyle::Action()), operatorSession),
        Maybe(Button("Next", [registryAction] { registryAction("meshcore.registry.next"); }, Utils::ConsoleStyle::Action()), operatorSession),
    });
    auto actions = Container::Vertical({signInButtons});
    Component localTest;
    if (IsLocalTestMode() && NetworkId().empty()) {
        struct LocalTestForm { std::string address; std::string account; std::string message; };
        auto form = std::make_shared<LocalTestForm>();
        const auto* configured = std::getenv("CELESTIA_AUTH_API_BASE_URL");
        form->address = configured && *configured ? configured : "http://127.0.0.1:8081";
        const auto fields = Container::Vertical({
            Input(&form->address, "Local Auth API address"),
            Input(&form->account, "Local test account ID"),
            Button("Sign in to test environment", [this, form] {
                const Core::CanvasMenuActionRequest request{"aegis_login", "aegis.login.approve-local",
                    {{"authApiUrl", form->address}, {"authenticatableIdentifier", form->account}}};
                form->message.clear();
                const auto result = OnMenuAction(request);
                form->account.clear();
                if (!result.Success) form->message = result.ErrorMessage;
            }),
        });
        localTest = Maybe(Collapsible("Local test sign-in", Renderer(fields, [fields, form] {
            return vbox({fields->Render(), paragraph(form->message) | color(Utils::ConsoleStyle::Notice)});
        })), [pending, operatorSession] { return !pending() && !operatorSession(); });
        actions->Add(localTest);
    }
    // The local Plan client includes the Gateway dashboard but no MeshCore.
    // Expose local registry and traffic controls only if their providers exist.
    const auto registryAvailable = [] {
        auto* mesh = MeshExtension();
        return dynamic_cast<Core::IMenuActionProvider*>(mesh) &&
               dynamic_cast<Core::ICanvasLiveFieldProvider*>(mesh);
    };
    actions->Add(Maybe(meshButtons, [operatorSession, registryAvailable] {
        return operatorSession() && registryAvailable();
    }));
    auto controls = Maybe(Collapsible("Manage network traffic", AegisDashboard::BuildMeshControls(*this)),
        [operatorSession] { return operatorSession() && dynamic_cast<Core::IMeshOperator*>(MeshExtension()); });
    actions->Add(controls);

    auto render = [this, signInButtons, localTest, meshButtons, controls, registryAvailable,
                   registryGeneration = std::uint64_t{0}]() mutable -> Element {
        AdvanceLogin();
        Phase phase;
        std::string address;
        std::string userCode;
        std::string message;
        long long secondsRemaining = 0;
        {
            std::lock_guard<std::mutex> lock(SessionMutex_);
            phase = Session_.phase;
            address = Session_.verificationUri;
            userCode = Session_.userCode;
            message = Session_.message;
            if (Session_.timing) {
                secondsRemaining = std::chrono::ceil<std::chrono::seconds>(
                    Session_.timing->expiry - std::chrono::steady_clock::now()).count();
            }
        }

        Elements rows;
        switch (phase) {
            case Phase::SignedOut:
                rows.push_back(paragraph("Start sign-in to get a code. You will sign in with your Nova ID account in your browser."));
                break;
            case Phase::Starting:
                rows.push_back(paragraph("Preparing your sign-in request…"));
                break;
            case Phase::AwaitingApproval:
                rows.push_back(text("Approve the sign-in") | ftxui::bold);
                rows.push_back(paragraph(address) | hyperlink(address) | underlined | color(Utils::ConsoleStyle::Accent));
                rows.push_back(paragraph("Sign in to Nova ID in your browser and confirm the code below."));
                rows.push_back(text("User code: " + userCode) | ftxui::bold);
                rows.push_back(text("Waiting for browser approval. Code expires in " +
                    std::to_string((std::max)(0LL, secondsRemaining)) + " seconds."));
                break;
            case Phase::Connected:
                rows.push_back(paragraph(NetworkStatus()) | ftxui::bold);
                message.clear();
                break;
            case Phase::Expired:
                rows.push_back(paragraph("Your sign-in expired. Sign in again to continue."));
                break;
            case Phase::Failed:
                break;
            case Phase::LocalSession:
                rows.push_back(paragraph("You are signed in to the local test environment."));
                break;
        }
        if (!message.empty()) rows.push_back(paragraph(message) | color(Utils::ConsoleStyle::Notice));
        rows.push_back(signInButtons->Render());
        if (localTest) rows.push_back(localTest->Render());

        const auto generation = OperatorSessionGeneration();
        if (generation != 0 && registryAvailable()) {
            if (registryGeneration != generation) {
                registryGeneration = generation;
                MeshRegistryAction("meshcore.registry.refresh");
            }
            std::string registry = "The Mesh registry is unavailable.";
            if (auto* provider = dynamic_cast<Core::ICanvasLiveFieldProvider*>(MeshExtension())) {
                provider->ReadCanvasLiveField("mesh.registry.election", registry);
            }
            rows.push_back(separatorLight());
            rows.push_back(text("Mesh nodes") | ftxui::bold);
            std::istringstream lines(registry);
            for (std::string line; std::getline(lines, line);) rows.push_back(paragraph(line));
            rows.push_back(meshButtons->Render());
        } else if (generation != 0) {
            rows.push_back(paragraph("Open Dashboard to manage this network through its Gateway."));
        }
        if (generation != 0) {
            rows.push_back(controls->Render());
        }
        return vbox(std::move(rows)) | yframe;
    };
    return Make<LoginView>(actions, std::move(render), [this] { CancelPendingLogin(); });
}

ftxui::Component AegisCoreModule::BuildCanvasMenuBody(const std::string& menuId) {
    if (menuId == "aegis_login") return BuildLoginView();
    if (menuId == "aegis_network_dashboard") {
        if (!IsNetworkAdmin()) return ftxui::Renderer([] {
            return ftxui::paragraph("Sign in as a network administrator to open this dashboard.");
        });
        return AegisDashboard::BuildView(*this);
    }
    return {};
}

bool AegisCoreModule::HasAuthenticatedAegisSession() const {
    std::lock_guard<std::mutex> lock(SessionMutex_);
    return Session_.phase == AegisLogin::Phase::LocalSession || AdminAccessLocked();
}

bool AegisCoreModule::AuthorizeRemoteControlDispatch(const std::string& targetId, const std::string& capability,
    Core::RemoteControlDispatchAuthorization& out, std::string& error) const {
    out.authorizationHeader.clear();
    if (targetId.empty() || capability != "mesh.remote.execute") { error = "Remote dispatch requires a declared target and mesh.remote.execute."; return false; }
    std::lock_guard<std::mutex> lock(SessionMutex_);
    if (Session_.phase == AegisLogin::Phase::Connected) {
        error = "The Nova ID dashboard credential is limited to the configured Gateway.";
        return false;
    }
    if (Session_.accessToken.empty()) { error = "An approved AegisCore session is required."; return false; }
    out.authorizationHeader = "Bearer " + Session_.accessToken;
    return true;
}

Core::CanvasMenuActionResult AegisCoreModule::OnMenuAction(const Core::CanvasMenuActionRequest& request) {
    Core::CanvasMenuActionResult result;
    if (request.ActionId == "aegis.login.approve-local") {
        result.Success = ApproveLocalBypass(request, result.ErrorMessage);
    } else if (request.ActionId == "aegis.login.logout") {
        Logout(true);
    }
    return result;
}
