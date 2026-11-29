#include "AegisCore.h"
#include "NetworkDashboard.h"
#include "NovaIdBrowser.h"

#include "Core/ExtensionRegistry.h"
#include "Core/NovaLog.h"
#include "ExtensionSpecific/ICanvasLiveFieldProvider.h"
#include "ExtensionSpecific/IPkceChallengeProvider.h"
#include "ExtensionSpecific/IOperatorCredentialVault.h"
#include "Utils/NetworkDashboardOrigin.h"
#include "../../Agents/HTTPAgent/Source/IHTTPAgent.h"
#include <algorithm>
#include <functional>
#include <json.hpp>
#include <cstdlib>
#include <memory>
#include <sstream>
#include <ftxui/component/component.hpp>
#include <ftxui/dom/elements.hpp>

namespace AegisDashboard {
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
    const auto* value = std::getenv("CELESTIA_LOCAL_TEST_MODE");
    return value && std::string_view(value) == "1";
}

bool IsSafeHttpUrl(const std::string& value) {
    return (value.rfind("http://", 0) == 0 || value.rfind("https://", 0) == 0) &&
           value.find_first_of(" \t\r\n\"'`|&;<>") == std::string::npos;
}

Core::IHTTPAgent* LoginTransport() {
    return dynamic_cast<Core::IHTTPAgent*>(
        Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("httpagent"));
}

std::string PortalOrigin(const std::string& gatewayOrigin) {
    const auto* origin = std::getenv("CELESTIA_NOVA_ID_PORTAL_ORIGIN");
    return origin && *origin ? origin : gatewayOrigin;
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

void AegisCoreModule::RestoreSavedOperatorSession() {
    std::lock_guard<std::mutex> lock(SessionMutex_);
    if (CheckedSavedSession_ || Session_.phase != AegisLogin::Phase::SignedOut) return;
    try {
        auto* vault = OperatorVault();
        if (!vault) return;
        CheckedSavedSession_ = true;
        const auto saved = vault->ReadOperatorSession();
        if (!saved || saved->size() > 16384) return;
        const auto payload = nlohmann::json::parse(*saved, nullptr, false);
        if (!payload.is_object() || !payload.contains("expires_at") || !payload["expires_at"].is_number_integer()) return;
        const auto expires = payload["expires_at"].get<std::int64_t>();
        const auto now = CurrentEpoch();
        const auto origin = Core::NetworkDashboardOrigin();
        const auto token = payload.value("token", std::string{});
        if (expires <= now || expires > now + 300 || payload.value("origin", std::string{}) != origin ||
            !AegisLogin::IsTrustedOrigin(origin, IsLocalTestMode()) || !AegisDashboard::IsAccountAccessToken(token)) return;
        Session_.gatewayOrigin = origin;
        Session_.accessToken = token;
        Session_.expiry = std::chrono::steady_clock::now() + std::chrono::seconds(expires - now);
        Session_.phase = AegisLogin::Phase::Connected;
        ++SessionGeneration_;
    } catch (...) {
        // A damaged or unavailable local vault must leave sign-in available.
    }
}

void AegisCoreModule::StartLogin() {
    std::lock_guard<std::mutex> lock(SessionMutex_);
    if (Session_.phase == AegisLogin::Phase::Starting || Session_.phase == AegisLogin::Phase::AwaitingApproval) return;
    Session_ = {};
    ++SessionGeneration_;
    try {
        Session_.localTest = IsLocalTestMode();
        Session_.gatewayOrigin = Core::NetworkDashboardOrigin();
        if (Session_.gatewayOrigin.empty()) {
            FailLogin("Configure CELESTIA_NETWORK_DASHBOARD_ORIGIN with the Gateway origin.");
            return;
        }
        Session_.portalOrigin = PortalOrigin(Session_.gatewayOrigin);
        if (!AegisLogin::IsTrustedOrigin(Session_.portalOrigin, Session_.localTest)) {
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
            Session_.gatewayOrigin, *Session_.pkce, Session_.localTest);
        if (!request) {
            FailLogin("Could not prepare a valid Nova ID request.");
            return;
        }
        Session_.phase = AegisLogin::Phase::Starting;
        LoginOperation_ = transport->DispatchSecureHttpsFuture(*request);
    } catch (...) {
        FailLogin("Could not start network sign-in. Try again.");
    }
}

bool AegisCoreModule::ApproveLocalBypass(const Core::CanvasMenuActionRequest& request, std::string& outError) {
    if (!IsLocalTestMode()) { outError = "Local sign-in is available only in explicit test mode."; return false; }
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
    if (!IsSafeHttpUrl(baseUrl)) { outError = "Configure a local test Auth API address first."; return false; }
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
        Session_ = {};
        Session_.accessToken = token;
        Session_.phase = AegisLogin::Phase::LocalSession;
        ++SessionGeneration_;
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
        if (LoginOperation_.valid()) {
            if (LoginOperation_.wait_for(std::chrono::seconds(0)) != std::future_status::ready) return;
            const auto response = LoginOperation_.get();
            if (Session_.phase == Phase::Starting) {
                const auto approval = AegisLogin::ParseDeviceAuthorization(response, Session_.portalOrigin, Session_.localTest);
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
                    try {
                        if (auto* vault = OperatorVault()) {
                            vault->SaveOperatorSession(nlohmann::json{{"origin", Session_.gatewayOrigin},
                                {"token", Session_.accessToken}, {"expires_at", CurrentEpoch() + result.expiresInSeconds}}.dump());
                        }
                    } catch (...) {}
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
            Session_.gatewayOrigin, Session_.deviceCode, *Session_.pkce, Session_.localTest);
        if (!transport || !request) {
            FailLogin("The native sign-in transport is unavailable.");
            return;
        }
        Session_.timing->nextPoll = now + Session_.timing->interval;
        LoginOperation_ = transport->DispatchSecureHttpsFuture(*request);
    } catch (...) {
        FailLogin("Could not check device approval. Start a new sign-in.");
    }
}

// Called with SessionMutex_ held. HTTPAgent owns the queued transport work,
// so dropping the future neither blocks the UI nor invokes unloaded Aegis code.
void AegisCoreModule::ResetLogin(AegisLogin::Phase phase) {
    LoginOperation_ = {};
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
            Session_.timing->Expired(std::chrono::steady_clock::now())) return;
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
            Session_.expiry > std::chrono::steady_clock::now()) {
            request.url = Session_.gatewayOrigin + "/api/auth/v1/authentication/logout";
            request.method = "POST";
            request.timeoutMs = 4000;
            request.maxResponseBytes = 4096;
            request.headers["Accept"] = "application/json";
            request.headers["Authorization"] = "Bearer " + Session_.accessToken;
        }
        ResetLogin(AegisLogin::Phase::SignedOut);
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
    std::lock_guard<std::mutex> lock(SessionMutex_);
    if (Session_.phase != AegisLogin::Phase::Connected || Session_.expiry <= std::chrono::steady_clock::now()) return 0;
    return SessionGeneration_;
}

bool AegisCoreModule::AuthorizeOperatorRequest(const std::string& origin, Core::SecureHttpsRequest& request,
                                              std::uint64_t& generation) const {
    generation = 0;
    std::lock_guard<std::mutex> lock(SessionMutex_);
    if (origin.empty() || Session_.phase != AegisLogin::Phase::Connected || Session_.gatewayOrigin != origin ||
        Session_.expiry <= std::chrono::steady_clock::now()) {
        return false;
    }
    const bool gatewayRoute = request.url.rfind(origin + "/api/auth/v1/", 0) == 0 ||
                              request.url.rfind(origin + "/api/cdn/v1/", 0) == 0;
    if (!gatewayRoute) return false;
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
        Maybe(Button("Sign in with Nova ID", [this] { StartLogin(); }), [pending, operatorSession] { return !pending() && !operatorSession(); }),
        Maybe(Button("Open Nova ID in browser", [this] { OpenApprovalBrowser(); }), canOpenBrowser),
        Maybe(Button("Cancel sign-in", [this] { CancelPendingLogin(); }), pending),
        Maybe(Button("Sign out", [this] { Logout(true); }), signedIn),
    });
    const auto meshButtons = Container::Horizontal({
        Maybe(Button("Refresh Mesh nodes", [registryAction] { registryAction("meshcore.registry.refresh"); }), operatorSession),
        Maybe(Button("Previous", [registryAction] { registryAction("meshcore.registry.previous"); }), operatorSession),
        Maybe(Button("Next", [registryAction] { registryAction("meshcore.registry.next"); }), operatorSession),
    });
    auto actions = Container::Vertical({signInButtons});
    Component localTest;
    if (IsLocalTestMode()) {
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
            return vbox({fields->Render(), paragraph(form->message) | color(Color::Yellow)});
        })), [pending, operatorSession] { return !pending() && !operatorSession(); });
        actions->Add(localTest);
    }
    actions->Add(Maybe(meshButtons, operatorSession));

    auto render = [this, signInButtons, localTest, meshButtons, registryGeneration = std::uint64_t{0}]() mutable -> Element {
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
                rows.push_back(text("Approve the sign-in") | bold);
                rows.push_back(paragraph(address) | hyperlink(address) | underlined | color(Color::Cyan));
                rows.push_back(paragraph("Sign in to Nova ID in your browser and confirm the code below."));
                rows.push_back(text("User code: " + userCode) | bold);
                rows.push_back(text("Waiting for browser approval. Code expires in " +
                    std::to_string((std::max)(0LL, secondsRemaining)) + " seconds."));
                break;
            case Phase::Connected:
                rows.push_back(text("Signed in to the network") | bold | color(Color::Green));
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
        if (!message.empty()) rows.push_back(paragraph(message) | color(Color::Yellow));
        rows.push_back(signInButtons->Render());
        if (localTest) rows.push_back(localTest->Render());

        const auto generation = OperatorSessionGeneration();
        if (generation != 0) {
            if (registryGeneration != generation) {
                registryGeneration = generation;
                MeshRegistryAction("meshcore.registry.refresh");
            }
            std::string registry = "The Mesh registry is unavailable.";
            if (auto* provider = dynamic_cast<Core::ICanvasLiveFieldProvider*>(MeshExtension())) {
                provider->ReadCanvasLiveField("mesh.registry.election", registry);
            }
            rows.push_back(separatorLight());
            rows.push_back(text("Mesh nodes") | bold);
            std::istringstream lines(registry);
            for (std::string line; std::getline(lines, line);) rows.push_back(paragraph(line));
            rows.push_back(meshButtons->Render());
        }
        return vbox(std::move(rows));
    };
    return Make<LoginView>(actions, std::move(render), [this] { CancelPendingLogin(); });
}

ftxui::Component AegisCoreModule::BuildCanvasMenuBody(const std::string& menuId) {
    if (menuId == "aegis_login") return BuildLoginView();
    if (menuId == "aegis_network_dashboard") return AegisDashboard::BuildView(*this);
    return {};
}

bool AegisCoreModule::HasAuthenticatedAegisSession() const {
    std::lock_guard<std::mutex> lock(SessionMutex_);
    return Session_.phase == AegisLogin::Phase::LocalSession ||
           (Session_.phase == AegisLogin::Phase::Connected && Session_.expiry > std::chrono::steady_clock::now());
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
