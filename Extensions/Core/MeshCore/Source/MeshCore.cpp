#include "MeshCore.h"
#include "MeshCoreClientDelegate.h"

#include "Core/ExtensionRegistry.h"
#include "Core/FTSTicker.h"
#include "Core/NovaLog.h"
#include "Core/ProgressTracker.h"
#include "ExtensionSpecific/IAegisOperatorSession.h"
#include "ExtensionSpecific/INetworkClientSession.h"
#include "ExtensionSpecific/ICanvasRuntimeSurfaceProvider.h"
#include "ExtensionSpecific/IRemoteControl.h"
#include "IHTTPAgent.h"
#include "KeyForgeDeploymentContracts.h"
#include "LocalContainerClient.h"
#include "MeshRegistrySnapshot.h"
#include "MeshRegistrySync.h"
#include "Utils/LocalAgentEndpointPolicy.h"
#include "Utils/NetworkDashboardOrigin.h"
#include <json.hpp>
#include <condition_variable>
#include <cstdlib>

#include <atomic>
#include <chrono>
#include <ctime>
#include <iomanip>
#include <sstream>
#include <string_view>
#include <utility>
#include <future>
#include <regex>
#include <algorithm>

namespace {

constexpr auto RegistrySnapshotLifetime = std::chrono::seconds(20);
constexpr std::size_t RegistryPageSize = 6;

Core::IAegisOperatorSession* FindOperatorSession() {
    return dynamic_cast<Core::IAegisOperatorSession*>(
        Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("aegiscore"));
}

std::future<Core::SecureHttpsResponse> ControlRequest(std::uint64_t expected, const nlohmann::json& body) {
    auto* session = FindOperatorSession();
    auto* network = dynamic_cast<Core::INetworkClientSession*>(session);
    auto* http = dynamic_cast<Core::IHTTPAgent*>(Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("httpagent"));
    if (!expected || !network || !http || session->OperatorSessionGeneration() != expected) return {};
    const auto origin = network->GatewayOrigin();
    Core::SecureHttpsRequest request;
    request.url = origin + Core::MeshControlPath;
    request.method = "POST";
    request.headers = {{"Accept", "application/json"}, {"Content-Type", "application/json"}};
    request.body = body.dump();
    request.timeoutMs = 5000;
    std::uint64_t generation = 0;
    if (!session->AuthorizeOperatorRequest(origin, request, generation) || generation != expected) return {};
    return http->DispatchSecureHttpsFuture(request);
}

std::string NowUtcIso8601() {
    const auto now = std::chrono::system_clock::now();
    const std::time_t timestamp = std::chrono::system_clock::to_time_t(now);
    std::tm utc{};
#if defined(_WIN32)
    gmtime_s(&utc, &timestamp);
#else
    utc = *std::gmtime(&timestamp);
#endif
    std::ostringstream stream;
    stream << std::put_time(&utc, "%Y-%m-%dT%H:%M:%SZ");
    return stream.str();
}

} // namespace

namespace MeshCore {

// The concrete delegate deliberately owns only local queue state. Transport is
// performed by MeshCore through the already hardened HTTPAgent surface; this
// keeps bearer material out of queued jobs and leaves a future messenger
// bridge free to implement IMeshClientDelegate without changing Canvas.
class MeshClientDelegateImpl final : public IMeshClientDelegate {
public:
    bool ConnectToAuthoritativeInstance(const std::string& instanceId) override {
        // Queueing a command is not a verified peer connection.
        (void)instanceId;
        return false;
    }

    void DisconnectFromAuthoritativeInstance() override {
        std::lock_guard<std::mutex> lock(Mutex_);
        ConnectedInstanceId_.clear();
    }

    bool IsConnectedToAuthoritativeInstance() const override {
        std::lock_guard<std::mutex> lock(Mutex_);
        return !ConnectedInstanceId_.empty();
    }

    std::string GetConnectedAuthoritativeInstanceId() const override {
        std::lock_guard<std::mutex> lock(Mutex_);
        return ConnectedInstanceId_;
    }

    bool DispatchJob(FMeshWorkJob job) override {
        if (job.JobId.empty() || job.RequestedInstanceId.empty()) return false;
        std::lock_guard<std::mutex> lock(Mutex_);
        const auto now = NowUtcIso8601();
        job.State = EMeshJobState::Pending;
        job.CreatedAtUtc = job.CreatedAtUtc.empty() ? now : job.CreatedAtUtc;
        job.UpdatedAtUtc = now;
        Jobs_[job.JobId] = std::move(job);
        return true;
    }

    bool PollJobResults() override {
        std::lock_guard<std::mutex> lock(Mutex_);
        for (auto& entry : Jobs_) {
            if (entry.second.State == EMeshJobState::Pending) {
                entry.second.State = EMeshJobState::Running;
                entry.second.UpdatedAtUtc = NowUtcIso8601();
            }
        }
        return true;
    }

    std::vector<FMeshWorkJob> GetJobSnapshot() const override {
        std::lock_guard<std::mutex> lock(Mutex_);
        std::vector<FMeshWorkJob> snapshot;
        snapshot.reserve(Jobs_.size());
        for (const auto& entry : Jobs_) snapshot.push_back(entry.second);
        return snapshot;
    }

    FMeshClientModeReport BuildReport() const override {
        FMeshClientModeReport report;
        std::lock_guard<std::mutex> lock(Mutex_);
        report.Total = static_cast<int>(Jobs_.size());
        for (const auto& entry : Jobs_) {
            if (entry.second.State == EMeshJobState::Completed) ++report.Completed;
            if (entry.second.State == EMeshJobState::Failed) ++report.Failed;
        }
        return report;
    }

    void CompleteJob(const std::string& jobId, bool succeeded, std::string error) {
        std::lock_guard<std::mutex> lock(Mutex_);
        const auto found = Jobs_.find(jobId);
        if (found == Jobs_.end()) return;
        found->second.State = succeeded ? EMeshJobState::Completed : EMeshJobState::Failed;
        found->second.ErrorMessage = std::move(error);
        found->second.UpdatedAtUtc = NowUtcIso8601();
    }

private:
    mutable std::mutex Mutex_;
    std::string ConnectedInstanceId_;
    std::map<std::string, FMeshWorkJob> Jobs_;
};

} // namespace MeshCore

struct MeshCoreModule::LocalRegistryState {
    std::mutex mutex;
    std::condition_variable completed;
    bool inFlight = false;
    bool stopping = false;
    bool lastSucceeded = false;
    std::string instanceId = "celestianova-local";
    std::string meshEndpoint = "http://127.0.0.1:9080";
    std::string authOrigin = "http://127.0.0.1:8000";
    std::optional<MeshCore::MeshElection> election;
    bool voter = false;
    bool replicaWorker = false;
    std::chrono::steady_clock::time_point lastAttempt{};
    std::chrono::steady_clock::time_point lastSuccess{};
    std::chrono::steady_clock::time_point started = std::chrono::steady_clock::now();
};

struct MeshCoreModule::LocalClientState {
    mutable std::mutex mutex;
    bool stopping = false, busy = false;
    unsigned long long generation = 0;
    std::string connected, message = "Disconnected. Discover the allowlisted local containers, then select one to connect.";
    std::string discovery = "No discovery checks have run.", capabilities;
    std::vector<std::string> actions;
    std::chrono::steady_clock::time_point verified{};
    std::chrono::steady_clock::time_point nextPoll{};
};

struct MeshCoreModule::RegistryViewState {
    enum class ReadStatus { Idle, Loading, Ready, NoOrigin, Denied, Unpublished, Unavailable };

    std::mutex mutex;
    bool inFlight = false;
    bool stopping = false;
    std::uint64_t sessionGeneration = 0;
    ReadStatus status = ReadStatus::Idle;
    std::optional<MeshCore::MeshRegistrySnapshot> snapshot;
    std::chrono::steady_clock::time_point receivedAt{};
    std::size_t page = 0;
};

std::future<Core::SecureHttpsResponse> MeshCoreModule::ListMeshTargets(std::uint64_t session) {
    return ControlRequest(session, {{"action", "list"}});
}

std::future<Core::SecureHttpsResponse> MeshCoreModule::ReviewMeshChange(
        std::uint64_t session, const Core::MeshChange& change) {
    static const std::regex label("[a-z0-9][a-z0-9.-]{0,62}");
    if (!change.term || !change.revision || !std::regex_match(change.service, label) ||
        !std::regex_match(change.id, label)) return {};
    nlohmann::json body{{"action", "prepare"}, {"operation", change.operation}, {"service", change.service},
                        {"id", change.id}, {"term", change.term}, {"instance_revision", change.revision}};
    if (change.operation == "weight") {
        if (change.weight < 1 || change.weight > 100) return {};
        body["weight"] = change.weight;
    } else if ((change.operation != "offline" && change.operation != "restore") || change.weight) return {};
    return ControlRequest(session, body);
}

std::future<Core::SecureHttpsResponse> MeshCoreModule::ConfirmMeshChange(
        std::uint64_t session, const std::string& ticket) {
    static const std::regex token("[A-Za-z0-9_-]{43}");
    if (!std::regex_match(ticket, token)) return {};
    return ControlRequest(session, {{"action", "confirm"}, {"ticket", ticket}});
}

void MeshCoreModule::RefreshRegistryView() {
    std::lock_guard<std::mutex> readLock(RegistryReadMutex_);
    const auto state = RegistryView_;
    auto* session = FindOperatorSession();
    if (!state || !session) return;
    const auto generation = session->OperatorSessionGeneration();
    if (generation == 0) return;

    const auto* network = dynamic_cast<const Core::INetworkClientSession*>(session);
    const auto origin = network ? network->GatewayOrigin() : Core::NetworkDashboardOrigin();
    Core::SecureHttpsRequest request;
    request.url = origin + "/api/auth/v1/network-admin/mesh/snapshot";
    request.method = "GET";
    request.headers.emplace("Accept", "application/json");
    request.headers.emplace("X-Epic-Nova-Auth-Operation", "network-admin.mesh.snapshot");
    request.timeoutMs = 4500;
    request.maxResponseBytes = MeshCore::MaxMeshRegistryResponseBytes;

    std::uint64_t authorizedGeneration = 0;
    const bool authorized = !origin.empty() && session->AuthorizeOperatorRequest(origin, request, authorizedGeneration) &&
        authorizedGeneration == generation;
    {
        std::lock_guard<std::mutex> lock(state->mutex);
        if (state->stopping || state->inFlight) return;
        state->sessionGeneration = generation;
        state->snapshot.reset();
        state->page = 0;
        state->status = authorized ? RegistryViewState::ReadStatus::Loading : RegistryViewState::ReadStatus::NoOrigin;
        if (!authorized) return;
        state->inFlight = true;
    }
    if (RegistryRead_.joinable()) RegistryRead_.join();

    const auto finish = [state](Core::SecureHttpsResponse reply) {
        using Status = RegistryViewState::ReadStatus;
        std::optional<MeshCore::MeshRegistrySnapshot> snapshot;
        auto status = Status::Unavailable;
        if (reply.transportSucceeded) {
            if (reply.statusCode == 401 || reply.statusCode == 403) status = Status::Denied;
            else if (reply.statusCode == 404) status = Status::Unpublished;
            else if (reply.statusCode == 200 && reply.publishedOperation == "network-admin.mesh.snapshot") {
                try { snapshot = MeshCore::ParseMeshRegistrySnapshot(reply.body); }
                catch (...) { /* A failed parse leaves the observation unavailable. */ }
                if (snapshot) status = Status::Ready;
            }
        }
        std::lock_guard<std::mutex> lock(state->mutex);
        if (!state->stopping) {
            state->status = status;
            state->snapshot = std::move(snapshot);
            state->receivedAt = std::chrono::steady_clock::now();
        }
        state->inFlight = false;
    };
    try {
        auto* http = dynamic_cast<Core::IHTTPAgent*>(Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("httpagent"));
        if (http) {
            auto reply = http->DispatchSecureHttpsFuture(request);
            RegistryRead_ = std::thread([finish, reply = std::move(reply)]() mutable {
                Core::SecureHttpsResponse response;
                try { response = reply.get(); }
                catch (...) { /* An interrupted request has no usable response. */ }
                finish(std::move(response));
            });
            return;
        }
    } catch (...) { /* Keep transport errors out of the UI. */ }
    finish({});
}

std::string MeshCoreModule::ReadRegistryView() const {
    const auto state = RegistryView_;
    auto* session = FindOperatorSession();
    const auto generation = session ? session->OperatorSessionGeneration() : 0;
    if (generation == 0) return "Sign in as a network administrator to read the network registry.";
    if (!state) return "The network registry reader is unavailable.";
    std::lock_guard<std::mutex> lock(state->mutex);
    using Status = RegistryViewState::ReadStatus;
    const auto status = state->sessionGeneration == generation ? state->status : Status::Idle;
    switch (status) {
        case Status::Idle: return "Refresh to read active Celestia instance registrations.";
        case Status::Loading: return "Reading active Celestia instance registrations...";
        case Status::NoOrigin: return "The network registry origin is unavailable for this Nova ID session.";
        case Status::Denied: return "Access denied. Check your network administrator role and sign in again.";
        case Status::Unpublished: return "The network registry read is unavailable at the configured origin.";
        case Status::Unavailable: return "The network registry did not return a usable response.";
        case Status::Ready: break;
    }
    if (!state->snapshot || std::chrono::steady_clock::now() - state->receivedAt >= RegistrySnapshotLifetime)
        return "The last registry observation expired. Refresh to read current instances.";

    const auto now = MeshCore::MeshRegistryClock::now();
    std::vector<const MeshCore::MeshRegistryLease*> active;
    for (const auto& lease : state->snapshot->leases) {
        if (lease.expiresAt > now) active.push_back(&lease);
    }
    std::ostringstream text;
    const auto& election = state->snapshot->election;
    if (election && !election->primary.empty() && election->expiresAt > now) {
        text << "Elected primary: " << election->primary << " (term " << election->term << ").\n";
    } else {
        text << "Elected primary unavailable.\n";
    }
    if (active.empty()) return text.str() + "No active instance registrations.";

    const auto lastPage = (active.size() - 1) / RegistryPageSize;
    const auto page = (std::min)(state->page, lastPage);
    text << "Active registrations: " << active.size() << " | Page " << page + 1 << " of " << lastPage + 1;
    const auto first = page * RegistryPageSize;
    const auto end = (std::min)(first + RegistryPageSize, active.size());
    for (auto i = first; i < end; ++i) {
        text << '\n' << active[i]->instanceId << " | " << active[i]->health;
    }
    return text.str();
}

void MeshCoreModule::MoveRegistryViewPage(bool forward) {
    const auto state = RegistryView_;
    auto* session = FindOperatorSession();
    const auto generation = session ? session->OperatorSessionGeneration() : 0;
    if (!state || generation == 0) return;
    std::lock_guard<std::mutex> lock(state->mutex);
    if (state->sessionGeneration != generation || !state->snapshot ||
        std::chrono::steady_clock::now() - state->receivedAt >= RegistrySnapshotLifetime) return;

    const auto now = MeshCore::MeshRegistryClock::now();
    const auto total = std::count_if(state->snapshot->leases.begin(), state->snapshot->leases.end(),
        [now](const auto& lease) { return lease.expiresAt > now; });
    if (total == 0) return;
    const auto lastPage = (static_cast<std::size_t>(total) - 1) / RegistryPageSize;
    const auto page = (std::min)(state->page, lastPage);
    state->page = forward ? (std::min)(page + 1, lastPage) : (page > 0 ? page - 1 : 0);
}

void MeshCoreModule::RefreshLocalConnection() {
    const auto state = LocalClient_;
    if (!state) return;
    {
        std::lock_guard<std::mutex> lock(state->mutex);
        if (state->stopping || state->busy || state->connected.empty() || std::chrono::steady_clock::now() < state->nextPoll) return;
    }
    StartLocalOperation("refresh", "");
}

bool MeshCoreModule::ReadCanvasLiveField(const std::string& key, std::string& value) const {
    if (key == "mesh.connections.peers") {
        const auto connectivity = GetInstanceConnectivitySnapshot();
        const auto count = connectivity.ConnectedInstanceCount;
        value = std::to_string(count) + (count == 1 ? " verified connection\n" : " verified connections\n") + connectivity.Summary;
        return true;
    }
    if (key == "mesh.registry.election") {
        value = ReadRegistryView();
        return true;
    }
    if (!LocalClient_) return false;
    std::lock_guard<std::mutex> lock(LocalClient_->mutex);
    if (key == "mesh.local.discovery") value = LocalClient_->discovery;
    else if (key == "mesh.local.capabilities") value = LocalClient_->capabilities.empty() ? "Capabilities appear only after a verified handshake." : LocalClient_->capabilities;
    else if (key == "mesh.local.status") {
        value = LocalClient_->busy ? "Working... " : "";
        value += LocalClient_->message;
        if (!LocalClient_->connected.empty() && std::chrono::steady_clock::now() - LocalClient_->verified > std::chrono::seconds(45))
            value += " Verification expired. Refresh status before another remote action.";
    } else return false;
    return true;
}

bool MeshCoreModule::StartLocalOperation(const std::string& operation, const std::string& selected) {
    // UI input, the polling ticker and shutdown share this lifecycle gate.
    std::lock_guard<std::mutex> operationLock(LocalOperationMutex_);
    if (!LocalClient_ || !Core::LocalAgentEndpointPolicy::Enabled()) return false;
    if (operation != "discover" && operation != "connect-auth" && operation != "connect-nova" &&
        operation != "refresh" && operation != "restart-php" && operation != "restart-authentication-mail-worker") return false;
    const auto state = LocalClient_;
    std::string targetId = selected;
    unsigned long long generation;
    {
        std::lock_guard<std::mutex> lock(state->mutex);
        if (state->busy || state->stopping) return false;
        if (targetId.empty() && operation != "discover") targetId = state->connected;
        if (targetId.empty() && operation != "discover") return false;
        state->busy = true; generation = ++state->generation;
        state->message = operation == "discover" ? "Checking real container identities..." : "Authenticating and checking " + targetId + "...";
        if (operation == "connect-auth" || operation == "connect-nova") { state->connected.clear(); state->capabilities.clear(); state->actions.clear(); }
    }
    if (LocalOperation_.joinable()) LocalOperation_.join();
    LocalOperation_ = std::thread([state, generation, operation, targetId] {
        std::string message, discovery, capabilities, connected;
        std::vector<std::string> actions;
        bool succeeded = false, actionPending = false;
        const auto cancelled = [&] { std::lock_guard<std::mutex> lock(state->mutex); return state->stopping || state->generation != generation; };
        const auto dispatch = [&](const std::string& endpoint, const std::string& method = "GET") {
            KeyForge::OAuthAuthenticatedResponse unavailable{false, 0, {}, "unavailable"};
            if (cancelled() || !Core::LocalAgentEndpointPolicy::Allows(endpoint)) return unavailable;
            auto* broker = dynamic_cast<KeyForge::IDeploymentSecretBroker*>(Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("keyforge"));
            if (!broker) return unavailable;
            KeyForge::OAuthAuthenticatedRequest request;
            request.application = {"meshcore", "celestia.local.operator", "auth-api-local",
                {"celestia.remote.read", "celestia.remote.restart"},
                {"celestianova.instance.auth-api-local", "celestianova.instance.novaverse-local"}, 300};
            const auto* configured = std::getenv("CELESTIA_AUTH_API_BASE_URL");
            request.tokenEndpoint = std::string(configured ? configured : "http://127.0.0.1:8000") + "/api/v1/oauth/token";
            request.resourceUrl = endpoint; request.method = method;
            request.timeoutMs = 5000; request.maxResponseBytes = 32768;
            request.headers.emplace("Accept", "application/json");
            auto promise = std::make_shared<std::promise<KeyForge::OAuthAuthenticatedResponse>>();
            auto future = promise->get_future();
            auto once = std::make_shared<std::atomic<bool>>(false);
            const auto complete = [promise, once](KeyForge::OAuthAuthenticatedResponse response) {
                if (!once->exchange(true)) promise->set_value(std::move(response));
            };
            if (!broker->DispatchOAuthAuthenticatedRequest(request, complete)) complete(unavailable);
            if (future.wait_for(std::chrono::seconds(45)) != std::future_status::ready) return unavailable;
            return future.get();
        };
        const auto failure = [](unsigned status) {
            if (status == 401) return std::string("Authentication expired or was rejected. Reconnect to obtain a fresh operator authorization.");
            if (status == 403) return std::string("Permission denied by the remote agent. No action was performed.");
            if (status == 429) return std::string("Remote request limit reached. Wait before retrying.");
            return std::string("The container is offline or its authenticated endpoint failed. No connection was established.");
        };
        try {
            for (const auto& target : MeshCore::LocalContainer::Targets()) {
                if (operation != "discover" && target.id != targetId) continue;
                if (cancelled()) break;
                const auto response = dispatch(target.endpoint + "/api/v1/instance");
                MeshCore::LocalContainer::Identity identity;
                const bool verified = response.accepted && MeshCore::LocalContainer::ParseIdentity(response.body, target, identity);
                if (operation == "discover") {
                    if (!discovery.empty()) discovery += "\n";
                    discovery += target.label + ": " + (verified ? "identity verified" : "offline, denied, or identity mismatch");
                    continue;
                }
                if (!verified) { message = response.accepted ? "Remote identity did not match the selected container. Connection rejected." : failure(response.statusCode); break; }
                if (operation.rfind("restart-", 0) == 0) {
                    if (std::find(identity.actions.begin(), identity.actions.end(), operation) == identity.actions.end()) {
                        message = "This container does not advertise the selected restart action. No action was sent."; break;
                    }
                    if (cancelled()) break;
                    const auto action = dispatch(target.endpoint + "/api/v1/actions/" + operation, "POST");
                    if (!action.accepted) { message = failure(action.statusCode); break; }
                }
                if (cancelled()) break;
                const auto status = dispatch(target.endpoint + "/api/v1/status");
                std::string summary;
                if (!status.accepted || !MeshCore::LocalContainer::ParseStatus(status.body, target, summary, &actionPending)) {
                    message = status.accepted ? "Remote status identity was invalid. Connection rejected." : failure(status.statusCode); break;
                }
                connected = target.id; actions = identity.actions;
                capabilities = "Verified capabilities: ";
                for (const auto& capability : identity.capabilities) { if (capabilities.back() != ' ') capabilities += ", "; capabilities += capability; }
                capabilities += ". Allowed actions: ";
                for (const auto& action : identity.actions) { if (capabilities.back() != ' ') capabilities += ", "; capabilities += action; }
                message = (operation.rfind("restart-", 0) == 0 ? "Restart acknowledged. " : "Connected. ") + summary;
                succeeded = true;
            }
            if (operation == "discover") message = "Discovery finished. Select a verified container to connect.";
            else if (message.empty()) message = "Operation cancelled or target unavailable.";
        } catch (...) { message = "Remote operation failed safely. No verified connection is active."; }
        std::lock_guard<std::mutex> lock(state->mutex);
        state->busy = false;
        if (state->stopping || state->generation != generation) return;
        state->message = message;
        if (operation == "discover") state->discovery = discovery;
        else {
            state->connected = succeeded ? connected : "";
            state->capabilities = succeeded ? capabilities : "";
            state->actions = succeeded ? actions : std::vector<std::string>{};
            if (succeeded) {
                state->verified = std::chrono::steady_clock::now();
                state->nextPoll = state->verified + std::chrono::seconds(actionPending ? 2 : 15);
            }
        }
    });
    return true;
}

void MeshCoreModule::PublishLocalHeartbeat() {
    const auto state = LocalRegistry_;
    if (!state) return;
    const auto completedOnce = std::make_shared<std::atomic<bool>>(false);
    std::optional<MeshCore::MeshElection> election;
    {
        std::lock_guard<std::mutex> lock(state->mutex);
        const auto now = std::chrono::steady_clock::now();
        const auto interval = std::chrono::seconds((state->voter || state->replicaWorker) ? 10 : 30);
        if (state->stopping || state->inFlight || now - state->lastAttempt < interval) return;
        election = state->election;
        state->lastAttempt = now;
        state->inFlight = true;
    }
    const auto complete = [state, completedOnce](KeyForge::OAuthAuthenticatedResponse response) {
        if (completedOnce->exchange(true)) return;
        std::lock_guard<std::mutex> lock(state->mutex);
        state->lastSucceeded = response.accepted && response.statusCode == 200;
        state->election = state->lastSucceeded ? MeshCore::ParseMeshHeartbeatElection(response.body) : std::nullopt;
        if (state->lastSucceeded) state->lastSuccess = std::chrono::steady_clock::now();
        state->inFlight = false;
        state->completed.notify_all();
    };
    try {
    auto* broker = dynamic_cast<KeyForge::IDeploymentSecretBroker*>(
        Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("keyforge"));
    if (!broker) { complete({false, 0, {}, "unavailable"}); return; }
    KeyForge::OAuthAuthenticatedRequest request;
    request.application = {"meshcore", "celestianova-local-registry", "auth-api-local",
        {"mesh.registry.read", "mesh.registry.write"}, {"celestianova"}, 600};
    request.tokenEndpoint = state->authOrigin + "/api/v1/oauth/token";
    request.resourceUrl = state->authOrigin + "/api/v1/celestia-instances/heartbeat";
    request.method = "POST";
    request.headers.emplace("Content-Type", "application/json");
    request.timeoutMs = 5000;
    request.maxResponseBytes = 16384;
    const auto uptime = std::chrono::duration_cast<std::chrono::seconds>(
        std::chrono::steady_clock::now() - state->started).count();
    const auto healthy = [](const char* id) {
        auto* provider = dynamic_cast<Core::INovaCapabilityProvider*>(
            Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance(id));
        return provider && provider->GetHealthSnapshot().status == "healthy";
    };
    const bool ingressReady = healthy("novagatewayservice") && healthy("novafirewallservice");
    // The scoped OAuth lease proves the identity of a voting or worker node.
    // Such nodes do not require the broader KeyForge bootstrap credential.
    const bool meshRole = state->voter || state->replicaWorker;
    const bool ready = healthy("novaapiservice") && (meshRole || (healthy("keyforge") && ingressReady));
    std::vector<std::string> capabilities{"status.snapshot"};
    if (ready && ingressReady) capabilities.push_back("local.ingress");
    if (state->voter) capabilities.push_back("mesh.primary");
    if (state->replicaWorker) capabilities.push_back("mesh.replica");
    auto heartbeat = nlohmann::json{{"instance_id", state->instanceId}, {"mesh_endpoint", state->meshEndpoint},
        {"health", ready ? "healthy" : "degraded"}, {"uptime_seconds", uptime}, {"capabilities", capabilities}};
    if (state->voter && ready && election && !election->candidate.empty()) {
        heartbeat["vote_term"] = election->term;
        heartbeat["vote_candidate"] = election->candidate;
    }
    request.body = heartbeat.dump();
    if (!broker->DispatchOAuthAuthenticatedRequest(request, complete)) complete({false, 0, {}, "unavailable"});
    }
    catch (...) { complete({false, 0, {}, "unavailable"}); }
}

MeshCoreModule::MeshCoreModule() = default;
MeshCoreModule::~MeshCoreModule() = default;

void MeshCoreModule::StartupModule() {
    ClientDelegate_ = std::make_unique<MeshCore::MeshClientDelegateImpl>();
    LocalClient_ = std::make_shared<LocalClientState>();
    RegistryView_ = std::make_shared<RegistryViewState>();
    const auto* local = std::getenv("CELESTIA_LOCAL_INTEGRATION");
    const auto* uiClient = std::getenv("CELESTIA_LOCAL_UI_CLIENT");
    const auto* voter = std::getenv("CELESTIA_MESH_PRIMARY_VOTER");
    const auto* replicaWorker = std::getenv("CELESTIA_MESH_REPLICA_WORKER");
    const auto* instance = std::getenv("CELESTIA_MESH_INSTANCE_ID");
    const auto* endpoint = std::getenv("CELESTIA_MESH_ENDPOINT");
    const auto* authOrigin = std::getenv("CELESTIA_MESH_AUTH_ORIGIN");
    const bool privateAuth = instance && *instance && endpoint && *endpoint &&
        authOrigin && std::string_view(authOrigin).substr(0, 8) == "https://";
    const bool voting = privateAuth && voter && std::string_view(voter) == "1";
    const bool servingReplicas = privateAuth && replicaWorker && std::string_view(replicaWorker) == "1";
    const auto* syncConfig = std::getenv("CELESTIA_MESH_SYNC_CONFIG");
    const auto* leaseSource = std::getenv("CELESTIA_MESH_LEASE_SOURCE");
    const std::string source = leaseSource ? leaseSource : "";
    const bool ui = uiClient && std::string_view(uiClient) == "1";
    const bool useHeartbeat = !syncConfig || source == "heartbeat";
    LocalRegistry_.reset();
    if (useHeartbeat && !ui && (voting || servingReplicas || (local && std::string_view(local) == "1"))) {
        LocalRegistry_ = std::make_shared<LocalRegistryState>();
        if (voting || servingReplicas) {
            LocalRegistry_->instanceId = instance;
            LocalRegistry_->meshEndpoint = endpoint;
            LocalRegistry_->authOrigin = authOrigin;
            LocalRegistry_->voter = voting;
            LocalRegistry_->replicaWorker = servingReplicas;
        }
    }
    if (syncConfig && !ui) {
        MeshCore::HeartbeatSource heartbeat;
        if (LocalRegistry_ && (voting || servingReplicas)) {
            heartbeat = {instance, authOrigin, [state = LocalRegistry_] {
                std::lock_guard<std::mutex> lock(state->mutex);
                return state->lastSucceeded && !state->stopping ? state->election : std::nullopt;
            }};
        }
        std::lock_guard<std::mutex> lock(RegistrySyncMutex_);
        RegistrySyncConfigured_ = true;
        try {
            RegistrySync_ = std::make_unique<MeshCore::MeshRegistrySync>(syncConfig, source, std::move(heartbeat));
        } catch (const std::exception&) {
            LocalRegistry_.reset();
            NOVA_LOG("[MeshCore] Registry sync configuration or local lock unavailable.", LogType::Warning);
        }
    }
    TickerHandle_ = Core::FTSTicker::GetCoreTicker().AddTicker([this](float) -> bool {
        PublishLocalHeartbeat();
        RefreshLocalConnection();
        return ClientDelegate_ && ClientDelegate_->PollJobResults();
    }, 2.0f);
    NOVA_LOG("[MeshCore] Client delegation queue and polling ticker initialized.", LogType::Log);
}

void MeshCoreModule::ShutdownModule() {
    Core::FTSTicker::GetCoreTicker().RemoveTicker(TickerHandle_);
    {
        std::lock_guard<std::mutex> lock(RegistrySyncMutex_);
        RegistrySync_.reset();
        RegistrySyncConfigured_ = false;
    }
    if (RegistryView_) {
        std::lock_guard<std::mutex> readLock(RegistryReadMutex_);
        {
            std::lock_guard<std::mutex> lock(RegistryView_->mutex);
            RegistryView_->stopping = true;
            RegistryView_->snapshot.reset();
        }
        if (RegistryRead_.joinable()) RegistryRead_.join();
    }
    {
        std::lock_guard<std::mutex> operationLock(LocalOperationMutex_);
        if (LocalClient_) {
            std::lock_guard<std::mutex> lock(LocalClient_->mutex);
            LocalClient_->stopping = true;
            ++LocalClient_->generation;
            LocalClient_->connected.clear();
        }
        if (LocalOperation_.joinable()) LocalOperation_.join();
    }
    if (LocalRegistry_) {
        std::unique_lock<std::mutex> lock(LocalRegistry_->mutex);
        LocalRegistry_->stopping = true;
        LocalRegistry_->completed.wait(lock, [this] { return !LocalRegistry_->inFlight; });
    }
    if (ClientDelegate_) ClientDelegate_->DisconnectFromAuthoritativeInstance();
    ClientDelegate_.reset();
    std::lock_guard<std::mutex> lock(ReceiptMutex_);
    Receipts_.clear();
    NOVA_LOG("[MeshCore] Client delegation stopped.", LogType::Log);
}

Core::CanvasMenuActionResult MeshCoreModule::OnMenuAction(const Core::CanvasMenuActionRequest& request) {
    Core::CanvasMenuActionResult result;
    constexpr std::string_view ownedPrefix = "meshcore::";
    std::string_view menuId = request.MenuId;
    if (menuId.substr(0, ownedPrefix.size()) == ownedPrefix) menuId.remove_prefix(ownedPrefix.size());
    if (request.ActionId == "invoke") {
        const auto selected = request.ContextValues.find("selectedExtension");
        if (selected != request.ContextValues.end() && selected->second == "meshcore") {
            result.NavigateToMenuId = "meshcore_main";
            return result;
        }
    }
    if (menuId == "meshcore_registry") {
        if (request.ActionId == "meshcore.registry.refresh") RefreshRegistryView();
        else if (request.ActionId == "meshcore.registry.previous") MoveRegistryViewPage(false);
        else if (request.ActionId == "meshcore.registry.next") MoveRegistryViewPage(true);
        else {
            result.Success = false;
            result.ErrorMessage = "Unknown network registry action.";
        }
        return result;
    }
    if (menuId == "meshcore_main" && request.ActionId == "meshcore.registry.open") {
        RefreshRegistryView();
        result.NavigateToMenuId = "meshcore_registry";
        return result;
    }
    if ((menuId == "meshcore_local" || menuId == "meshcore_maintenance") &&
        request.ActionId.rfind("meshcore.local.", 0) == 0) {
        const auto operation = request.ActionId.substr(std::string("meshcore.local.").size());
        if (operation == "disconnect") {
            if (LocalClient_) { std::lock_guard<std::mutex> lock(LocalClient_->mutex); ++LocalClient_->generation; LocalClient_->connected.clear(); LocalClient_->capabilities.clear(); LocalClient_->actions.clear(); LocalClient_->message = "Disconnected. In-flight responses cannot reconnect this session."; }
            result.Success = true; return result;
        }
        const auto target = operation == "connect-auth" ? "auth-api-local" : operation == "connect-nova" ? "novaverse-local" : "";
        result.Success = StartLocalOperation(operation, target);
        if (!result.Success) result.ErrorMessage = "Operation unavailable: wait for the active request, or connect a verified local container first.";
        return result;
    }
    if (menuId == "meshcore_remote" && request.ActionId == "meshcore.command.submit") {
        const auto target = request.ContextValues.find("targetId");
        const auto command = request.ContextValues.find("commandId");
        const auto receipt = SubmitRemoteCommand(target == request.ContextValues.end() ? "" : target->second,
                                                 command == request.ContextValues.end() ? "" : command->second);
        result.Success = receipt.accepted;
        result.ConfigUpdates["remoteStatus"] = "Mesh: " + receipt.message;
        if (!receipt.receiptId.empty()) result.ConfigUpdates["receiptId"] = receipt.receiptId;
        if (!receipt.accepted) result.ErrorMessage = receipt.message;
        return result;
    }
    if (menuId == "meshcore_remote" && request.ActionId == "meshcore.command.status") {
        const auto receiptId = request.ContextValues.find("receiptId");
        if (receiptId == request.ContextValues.end() || receiptId->second.empty()) {
            result.Success = false;
            result.ErrorMessage = "A Mesh command receipt ID is required.";
            return result;
        }
        std::lock_guard<std::mutex> lock(ReceiptMutex_);
        const auto found = Receipts_.find(receiptId->second);
        if (found == Receipts_.end()) {
            result.Success = false;
            result.ErrorMessage = "The requested Mesh command receipt is unavailable.";
            return result;
        }
        result.ConfigUpdates["remoteStatus"] = "Mesh: " + found->second.message;
        result.ConfigUpdates["receiptId"] = found->second.receiptId;
        return result;
    }
    result.Success = false;
    result.ErrorMessage = "Unknown MeshCore action.";
    return result;
}

MeshCore::FRemoteCommandReceipt MeshCoreModule::SubmitRemoteCommand(const std::string& targetId, const std::string& commandId) {
    MeshCore::FRemoteCommandReceipt receipt;
    if (targetId.empty() || commandId.empty()) {
        receipt.message = "A trusted target ID and allowlisted command ID are required.";
        return receipt;
    }
    auto* resolver = dynamic_cast<Core::IRemoteControlTargetResolver*>(Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("contentforge"));
    auto* sessions = dynamic_cast<Core::IAegisSessionCapabilityProvider*>(Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("aegiscore"));
    auto* transport = dynamic_cast<Core::IHTTPAgent*>(Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("httpagent"));
    if (!resolver || !sessions || !transport || !ClientDelegate_) {
        receipt.message = "Rejected: ContentForge, AegisCore, HTTPAgent, and the Mesh queue are required.";
        return receipt;
    }

    std::string url, method, requiredCapability, error;
    if (!resolver->ResolveAllowlistedRemoteControlRequest(targetId, commandId, url, method, requiredCapability, error)) {
        receipt.message = "Rejected: " + error;
        return receipt;
    }
    Core::RemoteControlDispatchAuthorization authorization;
    if (!sessions->AuthorizeRemoteControlDispatch(targetId, requiredCapability, authorization, error) || authorization.authorizationHeader.empty()) {
        receipt.message = "Rejected: " + error;
        return receipt;
    }

    static std::atomic<unsigned long long> nextReceipt{1};
    receipt.accepted = true;
    receipt.state = MeshCore::ERemoteCommandState::Queued;
    receipt.receiptId = "mesh-" + std::to_string(nextReceipt.fetch_add(1));
    receipt.message = "Authenticated Mesh command queued.";

    MeshCore::FMeshWorkJob job;
    job.JobId = receipt.receiptId;
    job.RequestedInstanceId = targetId;
    job.Payload = "{\"commandId\":\"" + commandId + "\"}";
    if (!ClientDelegate_->DispatchJob(std::move(job))) {
        receipt.accepted = false;
        receipt.state = MeshCore::ERemoteCommandState::Rejected;
        receipt.message = "Rejected: Mesh delegation queue could not accept the command.";
        return receipt;
    }
    UpdateRemoteReceipt(receipt.receiptId, receipt);

    Core::SecureHttpsRequest request;
    request.url = url;
    request.method = method;
    request.timeoutMs = 10000;
    request.maxResponseBytes = 65536;
    request.headers.emplace("Authorization", std::move(authorization.authorizationHeader));
    request.headers.emplace("Accept", "application/json");
    const auto receiptId = receipt.receiptId;
    const auto dispatchId = transport->DispatchSecureHttpsAsync(request, [this, receiptId](Core::SecureHttpsResponse response) {
        MeshCore::FRemoteCommandReceipt completed;
        completed.receiptId = receiptId;
        completed.accepted = response.transportSucceeded && response.statusCode >= 200 && response.statusCode < 300;
        completed.state = completed.accepted ? MeshCore::ERemoteCommandState::Accepted : MeshCore::ERemoteCommandState::Failed;
        completed.message = completed.accepted ? "Mesh command accepted by target." : "Mesh command failed or was rejected by target.";
        if (ClientDelegate_) ClientDelegate_->CompleteJob(receiptId, completed.accepted, completed.accepted ? "" : completed.message);
        UpdateRemoteReceipt(receiptId, completed);
        PublishToast(completed.accepted ? "MESH_COMMAND_ACCEPTED" : "MESH_COMMAND_FAILED", completed.message,
                     completed.accepted ? Core::CanvasNotificationSeverity::Info : Core::CanvasNotificationSeverity::Warning);
    });
    if (dispatchId.empty()) {
        receipt.accepted = false;
        receipt.state = MeshCore::ERemoteCommandState::Rejected;
        receipt.message = "Rejected: HTTPAgent could not queue the Mesh command.";
        ClientDelegate_->CompleteJob(receipt.receiptId, false, receipt.message);
        UpdateRemoteReceipt(receipt.receiptId, receipt);
    }
    PublishToast(receipt.accepted ? "MESH_COMMAND_QUEUED" : "MESH_COMMAND_REJECTED", receipt.message,
                 receipt.accepted ? Core::CanvasNotificationSeverity::Info : Core::CanvasNotificationSeverity::Warning);
    return receipt;
}

void MeshCoreModule::UpdateRemoteReceipt(const std::string& receiptId, const MeshCore::FRemoteCommandReceipt& receipt) {
    std::lock_guard<std::mutex> lock(ReceiptMutex_);
    Receipts_[receiptId] = receipt;
}

void MeshCoreModule::PublishToast(const std::string& title, const std::string& message, Core::CanvasNotificationSeverity severity) const {
    auto* canvas = dynamic_cast<Core::ICanvasRuntimeSurfaceProvider*>(Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("canvascore"));
    if (!canvas) return;
    Core::CanvasToastNotification toast;
    toast.Id = "meshcore." + title;
    toast.SourceExtensionId = "meshcore";
    toast.TargetMenuId = "meshcore_remote";
    toast.Title = title;
    toast.Message = message;
    toast.Severity = severity;
    canvas->PublishCanvasToast(toast);
}

Core::NovaCapabilityDescriptor MeshCoreModule::GetCapabilityDescriptor() const {
    Core::NovaCapabilityDescriptor descriptor;
    descriptor.providerId = "meshcore";
    descriptor.displayName = "MeshCore";
    descriptor.description = "Federation, delegated jobs, and authenticated remote management for Celestia Nova nodes.";
    descriptor.serviceCapabilities = { "mesh.discovery", "mesh.remote.execute", "mesh.node.list", "mesh.remote.command.submit", "mesh.remote.command.status", "mesh.remote.target.allowlist" };
    descriptor.healthEndpoints = { "/api/v1/health/meshcore" };
    descriptor.contentPacks = { "MeshClientMode" };
    descriptor.telemetryStreams = { "mesh.remote.calls", "mesh.node.count" };
    descriptor.grafanaDashboards = { "grafana://celestianova/meshcore-federation" };
    return descriptor;
}

Core::NovaHealthSnapshot MeshCoreModule::GetHealthSnapshot() const {
    Core::NovaHealthSnapshot health;
    {
        std::lock_guard<std::mutex> lock(RegistrySyncMutex_);
        if (RegistrySyncConfigured_) {
            using Status = MeshCore::MeshRegistrySync::Status;
            const auto status = RegistrySync_ ? RegistrySync_->GetStatus() : Status::Unavailable;
            health.status = status == Status::Primary || status == Status::Replica ? "healthy" : "degraded";
            health.summary = status == Status::Primary ? "This node holds the server registry lease." :
                status == Status::Replica ? "Received a server registry snapshot from the current primary." :
                "Server registry lease or snapshot unavailable.";
            return health;
        }
    }
    if (LocalRegistry_) {
        std::lock_guard<std::mutex> lock(LocalRegistry_->mutex);
        const bool fresh = LocalRegistry_->lastSucceeded && std::chrono::steady_clock::now() - LocalRegistry_->lastSuccess < std::chrono::seconds(45);
        health.status = fresh ? "healthy" : "degraded";
        health.summary = fresh ? "Authenticated local registry heartbeat accepted; peer connectivity is reported separately." : "Local registry heartbeat is missing, expired, or rejected.";
        return health;
    }
    const auto connectivity = GetInstanceConnectivitySnapshot();
    health.status = connectivity.ConnectedInstanceCount > 0 ? "healthy" : "degraded";
    health.summary = connectivity.Summary;
    return health;
}

Core::NovaInstanceConnectivitySnapshot MeshCoreModule::GetInstanceConnectivitySnapshot() const {
    Core::NovaInstanceConnectivitySnapshot snapshot;
    snapshot.ProviderId = "meshcore";
    std::string local;
    if (LocalClient_) {
        std::lock_guard<std::mutex> lock(LocalClient_->mutex);
        const bool fresh = !LocalClient_->connected.empty()
            && std::chrono::steady_clock::now() - LocalClient_->verified <= std::chrono::seconds(45);
        if (fresh) {
            local = LocalClient_->connected;
        }
    }
    const auto connectedPeer = ClientDelegate_ && ClientDelegate_->IsConnectedToAuthoritativeInstance()
        ? ClientDelegate_->GetConnectedAuthoritativeInstanceId() : std::string{};

    const auto label = [](const std::string& identifier) {
        const bool valid = identifier.size() <= 128 && std::all_of(identifier.begin(), identifier.end(), [](unsigned char byte) {
            return (byte >= 'a' && byte <= 'z') || (byte >= 'A' && byte <= 'Z') || (byte >= '0' && byte <= '9')
                || byte == '-' || byte == '_' || byte == '.' || byte == ':';
        });
        return valid ? identifier : std::string("unavailable identifier");
    };
    if (!local.empty()) {
        snapshot.ConnectedInstanceCount = 1;
        snapshot.Summary = "Verified local container: " + label(local) + ".";
    }
    if (!connectedPeer.empty()) {
        snapshot.ConnectedInstanceCount += connectedPeer == local ? 0 : 1;
        if (!snapshot.Summary.empty()) {
            snapshot.Summary += " ";
        }
        snapshot.Summary += "Authenticated Mesh peer: " + label(connectedPeer) + ".";
    }
    if (snapshot.ConnectedInstanceCount == 0) {
        snapshot.Role = Core::NovaInstanceConnectivityRole::Standalone;
        snapshot.Summary = "No authenticated instance is connected.";
    } else {
        snapshot.Role = Core::NovaInstanceConnectivityRole::Client;
    }
    return snapshot;
}

std::vector<Core::FExtensionCliArgDescriptor> MeshCoreModule::GetCliArgDescriptors() const {
    return {
        {"mesh-status", "Report verified MeshCore connections.", false},
        {"mesh-command", "Submit an allowlisted remote command as target-id:command-id.", true},
    };
}

void MeshCoreModule::ApplyCliArgs(const std::vector<Core::FExtensionCliArg>& args) {
    for (const auto& arg : args) {
        if (arg.Flag == "mesh-status") {
            const auto status = GetInstanceConnectivitySnapshot();
            NOVA_LOG(("[MeshCore] " + status.Summary).c_str(), LogType::Log);
        } else if (arg.Flag == "mesh-command") {
            const auto separator = arg.Value.find(':');
            if (separator == std::string::npos) { NOVA_LOG("[MeshCore] --mesh-command requires target-id:command-id.", LogType::Error); continue; }
            Core::ProgressTracker::Publish({"mesh-command", "meshcore", "Submitting authenticated Mesh command", 30, true});
            const auto receipt = SubmitRemoteCommand(arg.Value.substr(0, separator), arg.Value.substr(separator + 1));
            Core::ProgressTracker::Publish({"mesh-command", "meshcore", receipt.message, 100, false});
            NOVA_LOG(("[MeshCore] " + receipt.message).c_str(), receipt.accepted ? LogType::Log : LogType::Error);
        }
    }
}

NOVA_DECLARE_MODULE_FACTORY(NOVA_EXPORT, MeshCoreModule)
