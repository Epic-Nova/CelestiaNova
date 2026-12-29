#include "DeploymentRouting.h"
#include "Rust/Scheduler.h"
#include "GatewayListener.h"
#include "CertificateProvider.h"
#include "GatewayProtocol.h"
#include "HostableInfrastructure.h"
#include "ProviderRouting.h"
#include "PublishedAuthRoute.h"
#include "WorkloadGatewayRuntime.h"
#include "ExtensionSpecific/PublicApiCatalog.h"
#include "httplib.h"

#include <algorithm>
#include <array>
#include <atomic>
#include <charconv>
#include <chrono>
#include <cstdlib>
#include <condition_variable>
#include <fstream>
#include <memory>
#include <mutex>
#include <optional>
#include <regex>
#include <set>
#include <shared_mutex>
#include <thread>
#include <vector>

namespace {

using Gateway::ErrorBody;
using Gateway::Fault;
using Gateway::Json;
using HandlerResponse = httplib::Server::HandlerResponse;
namespace Catalog = Core::PublicApiCatalog;
namespace Deployments = Gateway::DeploymentRouting;
namespace Routing = Gateway::Routing;
namespace Infrastructure = Gateway::HostableInfrastructure;
namespace PublishedAuth = Gateway::PublishedAuth;

constexpr std::size_t MaximumRequestBytes = 16'384;
constexpr std::size_t MaximumDecisionBytes = 2048;
constexpr std::size_t RequestsPerConnection = 100;
constexpr auto AuthorityConnectionLifetime = std::chrono::seconds(30);
constexpr auto AuthorityIdleTimeout = std::chrono::seconds(3);
constexpr auto VerifyPath = "/api/v1/internal/workload/verify";
constexpr auto DeploymentVerifyPath = "/api/v1/internal/deployment/verify";
constexpr auto DiscoveryPath = "/api/v1/discovery/endpoints";
constexpr auto AuthServiceId = "auth-api";
constexpr auto CompatibilityAuthServiceId = "novaauthenticationproviderservice";
constexpr auto AuthorizedDiscoveryDeadline = std::chrono::milliseconds(3000);
constexpr std::size_t MaximumForwardedResponseBytes = 512 * 1024;
constexpr auto DiscoveryRefreshInterval = std::chrono::seconds(5);
constexpr auto DiscoveryDeadline = std::chrono::milliseconds(1250);
constexpr std::size_t DiscoveryPageSize = 16;
constexpr std::size_t MaximumDiscoveryPages = 2;
constexpr std::size_t MaximumPublishedAuthEndpoints = Catalog::MaximumEndpoints - 2;

std::string Environment(const char* name, const char* fallback = "") {
    const auto* value = std::getenv(name);
    return value && *value ? value : fallback;
}

bool CaseInsensitiveEquals(std::string_view lhs, std::string_view rhs) {
    const auto lower = [](char value) {
        return value >= 'A' && value <= 'Z' ? static_cast<char>(value + ('a' - 'A')) : value;
    };
    return lhs.size() == rhs.size() && std::equal(lhs.begin(), lhs.end(), rhs.begin(),
        [&](char a, char b) { return lower(a) == lower(b); });
}

std::string PrimaryCatalogOrigin() {
    const auto url = Environment("GATEWAY_PRIMARY_CATALOG_URL");
    constexpr std::string_view path = "/catalog";
    if (url.size() <= path.size() || std::string_view(url).substr(url.size() - path.size()) != path) return {};
    auto origin = url.substr(0, url.size() - path.size());
    static const std::regex tls(R"(^https://(?:[A-Za-z0-9][A-Za-z0-9.-]*|\[[0-9A-Fa-f:]+\])(?::[0-9]{1,5})?$)");
    if (std::regex_match(origin, tls) ||
        (Environment("GATEWAY_ALLOW_INTERNAL_HTTP") == "true" && origin == "http://celestia-primary:19080")) {
        return origin;
    }
    return {};
}

struct CatalogSelection {
    std::string environment;
    std::string deployment;
};

CatalogSelection ConfiguredCatalogSelection() {
    CatalogSelection selection{
        Environment("GATEWAY_CATALOG_ENVIRONMENT", Catalog::DefaultEnvironment.data()),
        Environment("GATEWAY_CATALOG_DEPLOYMENT", Catalog::DefaultDeployment.data()),
    };
    if (!Catalog::IsEnvironment(selection.environment) || !Catalog::IsDeployment(selection.deployment)) {
        throw std::runtime_error("Invalid Gateway catalog environment or deployment.");
    }
    return selection;
}

Catalog::Json LocalCatalogEntry(const std::string& descriptorPath, const CatalogSelection& selection) {
    try {
        const auto descriptor = Catalog::ReadDescriptor(std::filesystem::u8path(descriptorPath));
        if (descriptor.is_null() || descriptor.at("id") != "novagatewayservice") return nullptr;
        auto gateway = Catalog::RegisterDeclaration(Catalog::Declaration(descriptor), "novagatewayservice",
            Catalog::Text(descriptor.at("name"), 96), Catalog::Identifier(descriptor.at("version")), "healthy");
        if (!gateway.is_null()) {
            gateway["environment"] = selection.environment;
            gateway["deployment"] = selection.deployment;
        }
        return gateway;
    } catch (const Catalog::InvalidCatalog&) {
    } catch (const Json::exception&) {
    }
    return nullptr;
}

void CheckCatalogSelection(const httplib::Request& request, const CatalogSelection& selection) {
    std::string_view environment = selection.environment;
    std::string_view deployment = selection.deployment;
    bool environmentSeen = false;
    bool deploymentSeen = false;
    for (const auto& [key, value] : request.params) {
        if (key == "environment" && !environmentSeen) {
            environment = value;
            environmentSeen = true;
        } else if (key == "deployment" && !deploymentSeen) {
            deployment = value;
            deploymentSeen = true;
        } else {
            throw Fault(400, "invalid_catalog_selection", "Supply at most one environment and one deployment.");
        }
    }
    if (!Catalog::IsEnvironment(environment) || !Catalog::IsDeployment(deployment)) {
        throw Fault(400, "invalid_catalog_selection", "Supply a supported environment and deployment.");
    }
    if (environment != selection.environment || deployment != selection.deployment) {
        throw Fault(403, "catalog_selection_forbidden", "No authorized route is configured for this selection.");
    }
}

void ConfigureCatalogClient(httplib::Client& client) {
    if (!client.is_valid()) throw Catalog::InvalidCatalog();
    client.enable_server_certificate_verification(true);
    client.enable_server_hostname_verification(true);
    client.set_connection_timeout(1);
    client.set_read_timeout(2);
    client.set_write_timeout(1);
    client.set_follow_location(false);
    client.set_payload_max_length(Catalog::MaximumBytes);
}

Catalog::Json ParseCatalogResponse(const httplib::Result& response) {
    if (!response || response->status != 200) throw Catalog::InvalidCatalog();
    const auto contentType = response->get_header_value("Content-Type");
    if (!CaseInsensitiveEquals(contentType, "application/json") &&
        !CaseInsensitiveEquals(contentType, "application/json; charset=utf-8")) throw Catalog::InvalidCatalog();
    return Catalog::Parse(response->body);
}

int IntegerSetting(const char* name, const char* fallback, int minimum, int maximum);

class DeploymentPool {
    using Clock = std::chrono::steady_clock;
    using Millis = std::chrono::milliseconds;
    using Version = std::pair<std::uint64_t, std::uint64_t>;
    using Groups = std::array<std::vector<Routing::Candidate>, Deployments::Services.size()>;

public:
    DeploymentPool(const Deployments::Registry& registry, const std::string& primaryOrigin, const CatalogSelection& selection)
        : registry_(registry), primaryOrigin_(primaryOrigin), selection_(selection) {
        if (registry_.sharedRoutes.empty()) return;
        if (refreshInterval_ + refreshBudget_ > maxAge_)
            throw std::runtime_error("Gateway routing expiry is shorter than its refresh budget.");
        std::size_t slot = 0;
        for (const auto& entry : registry.instances) targets_.at(slot++) = &entry.second;
        const auto limit = IntegerSetting("GATEWAY_ROUTING_MAX_INFLIGHT", "64", 1, 256);
        for (auto& scheduler : schedulers_) scheduler = std::make_unique<Routing::Scheduler>(limit);
        // Prime once before listening. The background owner alone performs
        // subsequent network I/O, never on a request thread or under the gate.
        Refresh();
        worker_ = std::thread([this] {
            std::unique_lock<std::mutex> wait(stopMutex_);
            while (!stopCv_.wait_for(wait, refreshInterval_, [this] { return stopping_; })) {
                wait.unlock();
                Refresh();
                wait.lock();
            }
        });
    }

    ~DeploymentPool() {
        {
            std::lock_guard<std::mutex> lock(stopMutex_);
            stopping_ = true;
        }
        stopCv_.notify_one();
        if (worker_.joinable()) worker_.join();
    }

    struct Lease {
        const Deployments::Instance& target;
        Routing::Scheduler& scheduler;
        Routing::Candidate row;
        Clock::time_point started = Clock::now();
        bool failed = true;

        Lease(const Deployments::Instance& instance, Routing::Scheduler& owner, Routing::Candidate reservation)
            : target(instance), scheduler(owner), row(reservation) {}
        Lease(const Lease&) = delete;
        Lease& operator=(const Lease&) = delete;
        ~Lease() {
            const auto elapsed = std::chrono::duration_cast<std::chrono::microseconds>(Clock::now() - started);
            scheduler.Finish(row, elapsed.count(), failed);
        }
    };

    std::optional<Lease> Select(const Deployments::SharedRoute& route) {
        std::shared_lock<std::shared_mutex> lock(gate_);
        if (Clock::now() < expires_ && (!validUntil_ || validUntil_ > UnixSeconds())) {
            const auto surface = static_cast<std::size_t>(route.surface);
            const auto& group = groups_.at(surface);
            auto& scheduler = *schedulers_.at(surface);
            const auto slot = scheduler.Reserve(group);
            // Validate the scheduler's answer against this exact allowlist.
            for (const auto& row : group) {
                if (row.slot == slot) {
                    ++selected_;
                    return std::optional<Lease>(std::in_place, *targets_[slot], scheduler, row);
                }
            }
        }
        ++unavailable_;
        return std::nullopt;
    }

    void RecordUpstreamFailure() { ++upstreamFailures_; }

    Json Metrics() const {
        return {{"selected", selected_.load(std::memory_order_relaxed)},
                {"unavailable", unavailable_.load(std::memory_order_relaxed)},
                {"upstream_failures", upstreamFailures_.load(std::memory_order_relaxed)},
                {"refreshes", refreshes_.load(std::memory_order_relaxed)},
                {"refresh_failures", refreshFailures_.load(std::memory_order_relaxed)}};
    }

private:
    static std::uint64_t UnixSeconds() {
        return std::chrono::duration_cast<std::chrono::seconds>(
            std::chrono::system_clock::now().time_since_epoch()).count();
    }

    void Refresh() {
        ++refreshes_;
        try {
            const auto sent = Clock::now();
            if (!client_ || sent >= renewClient_) {
                client_ = std::make_unique<httplib::Client>(primaryOrigin_);
                ConfigureCatalogClient(*client_);
                client_->set_connection_timeout(refreshBudget_);
                client_->set_read_timeout(refreshBudget_);
                client_->set_write_timeout(refreshBudget_);
                client_->set_max_timeout(refreshBudget_);
                client_->set_keep_alive(true);
                renewClient_ = sent + std::chrono::seconds(30);
            }
            const auto response = client_->Get("/routing/eligibility", httplib::Headers{{"Accept", "application/json"}});
            const auto next = Deployments::ReadEligibility(ParseCatalogResponse(response), registry_,
                                                           selection_.environment, selection_.deployment);
            const auto now = Clock::now();
            const auto epoch = UnixSeconds();
            if ((requireRevision_ && !next.version) || (version_ && next.version < version_) ||
                (next.version && next.validUntil <= epoch) || now >= sent + maxAge_)
                throw Catalog::InvalidCatalog();

            Groups groups;
            std::uint32_t slot = 0;
            for (const auto& [authority, instance] : registry_.instances) {
                if (const auto entry = next.healthy.find(authority); entry != next.healthy.end()) {
                    auto& group = groups.at(static_cast<std::size_t>(instance.service.surface));
                    group.push_back({next.version ? next.version->first : 0, entry->second.revision, slot, entry->second.weight});
                }
                ++slot;
            }
            std::unique_lock<std::shared_mutex> lock(gate_);
            groups_.swap(groups);
            version_ = next.version;
            expires_ = sent + maxAge_;
            validUntil_ = next.validUntil;
        } catch (...) {
            // Invalid responses, missed deadlines and lost authority all fail
            // closed. Keep the high-water mark to reject a replay on recovery.
            ++refreshFailures_;
            client_.reset();
            std::unique_lock<std::shared_mutex> lock(gate_);
            expires_ = Clock::time_point::min();
        }
    }

    const Deployments::Registry& registry_;
    const std::string& primaryOrigin_;
    const CatalogSelection& selection_;
    const Millis refreshInterval_{IntegerSetting("GATEWAY_ROUTING_REFRESH_MS", "250", 50, 2000)};
    const Millis refreshBudget_{IntegerSetting("GATEWAY_ROUTING_TIMEOUT_MS", "1000", 100, 5000)};
    const Millis maxAge_{IntegerSetting("GATEWAY_ROUTING_MAX_AGE_MS", "1500", 150, 10000)};
    const bool requireRevision_ = IntegerSetting("GATEWAY_ROUTING_REQUIRE_REVISION", "0", 0, 1) != 0;
    std::unique_ptr<httplib::Client> client_;
    Clock::time_point renewClient_{};
    std::optional<Version> version_;
    std::shared_mutex gate_;
    Clock::time_point expires_ = Clock::time_point::min();
    std::uint64_t validUntil_ = 0;
    Groups groups_;
    std::array<const Deployments::Instance*, Deployments::MaximumInstances> targets_{};
    std::array<std::unique_ptr<Routing::Scheduler>, Deployments::Services.size()> schedulers_{};
    std::atomic<std::uint64_t> selected_{0}, unavailable_{0}, upstreamFailures_{0}, refreshes_{0}, refreshFailures_{0};
    std::mutex stopMutex_;
    std::condition_variable stopCv_;
    bool stopping_ = false;
    std::thread worker_;
};

Catalog::Json FetchPrimaryCatalog(const std::string& origin, const Catalog::Json& localEntry,
                                  const CatalogSelection& selection) {
    if (origin.empty()) throw Catalog::InvalidCatalog();
    httplib::Client client(origin);
    ConfigureCatalogClient(client);
    client.set_max_timeout(std::chrono::seconds(2));
    auto content = ParseCatalogResponse(client.Get("/catalog", httplib::Headers{{"Accept", "application/json"}}));
    auto& services = content.at("data").at("services");
    if (!services.is_array() || services.size() > Catalog::MaximumServices) throw Catalog::InvalidCatalog();
    if (!localEntry.is_null()) services.push_back(localEntry);
    return Catalog::Sanitize(content, selection.environment, selection.deployment);
}

std::size_t BoundedCatalogInteger(const Catalog::Json& value, std::size_t maximum) {
    if (!value.is_number_unsigned()) throw Catalog::InvalidCatalog();
    const auto number = value.get<std::uint64_t>();
    if (number > maximum) throw Catalog::InvalidCatalog();
    return static_cast<std::size_t>(number);
}

struct AuthPublication {
    Catalog::Json endpoints = Catalog::Json::array();
    bool routeBinding = false;
};

class AuthCatalogDiscovery {
    using Clock = std::chrono::steady_clock;

public:
    explicit AuthCatalogDiscovery(std::string origin) : origin_(std::move(origin)) {}

    std::shared_ptr<const AuthPublication> GetPublishedEndpoints() {
        {
            std::unique_lock<std::mutex> lock(mutex_);
            if (Clock::now() < refreshAfter_) return cached_;
            if (refreshing_) {
                refreshCompleted_.wait_for(lock, DiscoveryDeadline, [this] { return !refreshing_; });
                return Clock::now() < refreshAfter_ ? cached_ : nullptr;
            }
            refreshing_ = true;
        }
        std::shared_ptr<const AuthPublication> updated;
        try {
            updated = std::make_shared<AuthPublication>(Fetch());
        } catch (...) {
            // An unavailable publication supplies no operation metadata.
        }

        std::lock_guard<std::mutex> lock(mutex_);
        cached_ = std::move(updated);
        refreshAfter_ = Clock::now() + DiscoveryRefreshInterval;
        refreshing_ = false;
        refreshCompleted_.notify_all();
        return cached_;
    }


private:
    AuthPublication Fetch() const {
        const auto deadline = Clock::now() + DiscoveryDeadline;
        httplib::Client client(origin_);
        ConfigureCatalogClient(client);
        client.set_keep_alive(true);
        httplib::Headers headers{{"Accept", "application/json"}};
        AuthPublication publication;
        std::set<std::string> operations;
        std::size_t total = 0;
        for (std::size_t page = 1; page <= MaximumDiscoveryPages; ++page) {
            const auto remaining = std::chrono::duration_cast<std::chrono::milliseconds>(deadline - Clock::now());
            if (remaining.count() <= 0) throw Catalog::InvalidCatalog();
            client.set_connection_timeout(std::min(remaining, std::chrono::milliseconds(1000)));
            client.set_read_timeout(remaining);
            client.set_write_timeout(remaining);
            client.set_max_timeout(remaining);
            const auto path = std::string(DiscoveryPath) + "?page=" + std::to_string(page) +
                "&per_page=" + std::to_string(DiscoveryPageSize);
            const auto response = client.Get(path, headers);
            const auto document = ParseCatalogResponse(response);
            if (Clock::now() > deadline) throw Catalog::InvalidCatalog();
            const auto& pagination = document.at("pagination");
            const auto& data = document.at("data");
            const auto published = BoundedCatalogInteger(pagination.at("total"), MaximumPublishedAuthEndpoints);
            const auto binding = document.find("route_binding");
            const bool routeBinding = binding != document.end() && binding->is_number_integer() && *binding == 1;
            if (page == 1) {
                total = published;
                publication.routeBinding = routeBinding;
            }
            if (!document.at("schema_version").is_number_integer() || document.at("schema_version") != 1 ||
                BoundedCatalogInteger(pagination.at("page"), MaximumDiscoveryPages) != page ||
                BoundedCatalogInteger(pagination.at("per_page"), DiscoveryPageSize) != DiscoveryPageSize ||
                published != total || routeBinding != publication.routeBinding || !data.is_array() ||
                data.size() != std::min(DiscoveryPageSize, total - publication.endpoints.size())) {
                throw Catalog::InvalidCatalog();
            }

            for (const auto& item : data) {
                auto endpoint = Catalog::Endpoint(item);
                const auto& endpointPath = endpoint.at("path").get_ref<const std::string&>();
                static const std::regex external(R"(^/api/(?:[a-z][a-z0-9-]{0,31}/)?v1/(.+)$)");
                std::smatch route;
                if (!std::regex_match(endpointPath, route, external) || route[1] == "internal" ||
                    route[1].str().rfind("internal/", 0) == 0 || !endpoint.contains("authentication") ||
                    !operations.insert(endpoint.at("operation").get<std::string>()).second) throw Catalog::InvalidCatalog();
                publication.endpoints.push_back(std::move(endpoint));
            }
            if (publication.endpoints.size() == total) return publication;
        }
        throw Catalog::InvalidCatalog();
    }

    const std::string origin_;
    std::mutex mutex_;
    std::condition_variable refreshCompleted_;
    std::shared_ptr<const AuthPublication> cached_;
    Clock::time_point refreshAfter_ = Clock::time_point::min();
    bool refreshing_ = false;
};

std::string FetchPublicCatalog(const std::string& origin, const Catalog::Json& localEntry,
                               AuthCatalogDiscovery& discovery, const CatalogSelection& selection) {
    auto catalog = FetchPrimaryCatalog(origin, localEntry, selection);
    auto& services = catalog.at("data").at("services");
    const auto findService = [&](const char* id) {
        return std::find_if(services.begin(), services.end(), [id](const auto& service) { return service.at("id") == id; });
    };
    auto auth = findService(AuthServiceId);
    if (auth == services.end()) auth = findService(CompatibilityAuthServiceId);
    if (auth == services.end()) return catalog.dump();

    const auto published = discovery.GetPublishedEndpoints();
    if (published) {
        const auto registered = *auth;
        auto& endpoints = auth->at("endpoints");
        if (endpoints.size() + published->endpoints.size() <= Catalog::MaximumEndpoints) {
            for (const auto& endpoint : published->endpoints) endpoints.push_back(Catalog::Json(endpoint));
            try {
                return Catalog::Sanitize(catalog, selection.environment, selection.deployment).dump();
            } catch (const Catalog::InvalidCatalog&) {
                *auth = registered;
            }
        }
    }
    if (auth->at("health") != "unhealthy") {
        (*auth)["health"] = "degraded";
        auth->erase("observed_at");
    }
    return catalog.dump();
}

std::string ReadCredential(const std::string& path) {
    std::ifstream file(path, std::ios::binary);
    if (!file) throw std::runtime_error("Gateway verifier credential is unavailable.");
    std::array<char, 65> bytes{};
    file.read(bytes.data(), static_cast<std::streamsize>(bytes.size()));
    if (!file.eof() || file.bad()) throw std::runtime_error("Invalid Gateway verifier credential.");
    std::string token(bytes.data(), static_cast<std::size_t>(file.gcount()));
    const auto last = token.find_last_not_of(" \t\r\n");
    if (last != std::string::npos) token.resize(last + 1);
    if (token.size() != 43 || !Gateway::IsBase64Url(token)) {
        throw std::runtime_error("Invalid Gateway verifier credential.");
    }
    return token;
}

int IntegerSetting(const char* name, const char* fallback, int minimum, int maximum) {
    const auto value = Environment(name, fallback);
    int number = 0;
    const auto parsed = std::from_chars(value.data(), value.data() + value.size(), number);
    if (parsed.ec != std::errc{} || parsed.ptr != value.data() + value.size() ||
        number < minimum || number > maximum) {
        throw std::runtime_error(std::string("Invalid Gateway setting: ") + name);
    }
    return number;
}

std::string InstanceDevHttpPort(const CatalogSelection& selection) {
    constexpr auto setting = "GATEWAY_INSTANCE_DEV_HTTP_PORT";
    if (selection.environment != "development" || Environment("GATEWAY_ALLOW_INTERNAL_HTTP") != "true" ||
        Environment(setting).empty()) return {};
    return std::to_string(IntegerSetting(setting, "", 1, 65535));
}

struct HttpSettings {
    std::size_t workers = IntegerSetting("GATEWAY_HTTP_MAX_WORKERS", "64", 8, 256);
    std::size_t pending = IntegerSetting("GATEWAY_HTTP_PENDING_CONNECTIONS", "128", 1, 1024);
    int idleSeconds = IntegerSetting("GATEWAY_HTTP_KEEP_ALIVE_SECONDS", "2", 1, 5);
};

class AuthorityVerifier {
    using Clock = std::chrono::steady_clock;
    struct Connection {
        std::unique_ptr<httplib::Client> client;
        Clock::time_point created;
        Clock::time_point lastUsed;
    };

public:
    AuthorityVerifier(std::string origin, std::string credential, std::size_t connectionCapacity)
        : origin_(std::move(origin)), credential_(std::move(credential)), capacity_(connectionCapacity) {
        if (!origin_.empty() && origin_.back() == '/') origin_.pop_back();
        static const std::regex allowedTls(R"(^https://(?:[A-Za-z0-9][A-Za-z0-9.-]*|\[[0-9A-Fa-f:]+\])(?::[0-9]{1,5})?$)");
        const bool local = Environment("GATEWAY_ALLOW_INTERNAL_HTTP") == "true" && origin_ == "http://auth-api:8080";
        if ((!local && !std::regex_match(origin_, allowedTls)) || !httplib::Client(origin_).is_valid()) {
            throw std::runtime_error("Invalid Gateway Auth API verifier origin.");
        }
        idle_.reserve(capacity_);
    }

    const std::string& Origin() const { return origin_; }

    bool Verify(std::string_view bearer, std::string_view shard, std::string_view capability) {
        const auto decision = PostDecision(VerifyPath, bearer, {{"shard_id", shard}, {"capability", capability}});
        if (!decision.at("allowed").get<bool>()) return false;
        if (!decision.value("token_allowed", false) || !decision.value("profile_allowed", false)) {
            throw std::runtime_error("Invalid Gateway verifier decision.");
        }
        return true;
    }

    void AuthorizeDiscovery(const std::string& origin, httplib::Headers& headers) const {
        // Never disclose the verifier credential to a discovered replica or an HTTP endpoint.
        if (origin == origin_ && origin.compare(0, 8, "https://") == 0)
            headers.emplace("X-Infra-Authority", credential_);
    }

    bool VerifyDeployment(std::string_view bearer, const Deployments::Instance& instance,
                          const CatalogSelection& selection) {
        Json input = {{"instance_id", instance.id},
            {"environment", selection.environment}, {"deployment", selection.deployment}};
        if (const auto shard = Environment("GATEWAY_SHARD"); !shard.empty()) input["shard"] = shard;
        return PostDecision(DeploymentVerifyPath, bearer, input).at("allowed").get<bool>();
    }

private:
    Json PostDecision(const char* path, std::string_view bearer, const Json& input) {
        auto connection = Acquire();
        const httplib::Headers headers = {{"Authorization", "Bearer " + std::string(bearer)},
            {"X-Infra-Authority", credential_}, {"Accept", "application/json"}};
        const auto response = connection.client->Post(path, headers, input.dump(), "application/json");
        if (!response) throw std::runtime_error("Gateway verifier transport failed.");
        Release(std::move(connection));
        if (response->status == 401 || response->status == 403 || response->status == 422) return {{"allowed", false}};
        if (response->status != 200) throw std::runtime_error("Gateway verifier is unavailable.");
        auto decision = Json::parse(response->body, nullptr, false);
        if (!decision.is_object() || !decision.contains("allowed") || !decision.at("allowed").is_boolean()) {
            throw std::runtime_error("Invalid Gateway verifier decision.");
        }
        return decision;
    }

    Connection Acquire() {
        const auto now = Clock::now();
        for (;;) {
            Connection connection;
            {
                std::lock_guard<std::mutex> lock(mutex_);
                if (idle_.empty()) break;
                connection = std::move(idle_.back());
                idle_.pop_back();
            }
            if (now - connection.created < AuthorityConnectionLifetime &&
                now - connection.lastUsed < AuthorityIdleTimeout) {
                return connection;
            }
        }

        auto client = std::make_unique<httplib::Client>(origin_);
        client->enable_server_certificate_verification(true);
        client->enable_server_hostname_verification(true);
        client->set_connection_timeout(1);
        client->set_read_timeout(3);
        client->set_write_timeout(1);
        client->set_max_timeout(std::chrono::seconds(3));
        client->set_follow_location(false);
        client->set_payload_max_length(MaximumDecisionBytes);
        client->set_tcp_nodelay(true);
        client->set_keep_alive(true);
        return {std::move(client), now, now};
    }

    void Release(Connection connection) {
        const auto now = Clock::now();
        if (now - connection.created >= AuthorityConnectionLifetime) return;
        connection.lastUsed = now;
        std::lock_guard<std::mutex> lock(mutex_);
        if (idle_.size() < capacity_) idle_.push_back(std::move(connection));
    }

    std::string origin_;
    const std::string credential_;
    const std::size_t capacity_;
    std::mutex mutex_;
    std::vector<Connection> idle_;
};

void SendJson(httplib::Response& response, int status, std::string body) {
    response.status = status;
    response.set_header("Cache-Control", "no-store");
    response.set_header("X-Content-Type-Options", "nosniff");
    response.set_content(std::move(body), "application/json; charset=utf-8");
}

void Send(httplib::Response& response, int status, const Json& body) {
    SendJson(response, status, body.dump());
}

void SendFault(httplib::Response& response, const Fault& fault) {
    if (fault.status == 401) response.set_header("WWW-Authenticate", "Bearer");
    Send(response, fault.status, ErrorBody(fault));
}

std::string Bearer(const httplib::Request& request) {
    const auto header = request.get_header_value("Authorization");
    const auto authRequired = [] {
        return Fault(401, "unauthenticated", "A workload bearer token is required.");
    };
    if (request.get_header_value_count("Authorization") != 1 || header.size() > 7800 || header.size() < 8 ||
        !CaseInsensitiveEquals(std::string_view(header).substr(0, 7), "Bearer ")) {
        throw authRequired();
    }
    std::string_view token = std::string_view(header).substr(7);
    for (int segment = 0; segment < 2; ++segment) {
        const auto separator = token.find('.');
        if (separator == std::string_view::npos || !Gateway::IsBase64Url(token.substr(0, separator))) {
            throw authRequired();
        }
        token.remove_prefix(separator + 1);
    }
    if (!Gateway::IsBase64Url(token)) throw authRequired();
    return header.substr(7);
}

Json ParseInput(const httplib::Request& request) {
    static const std::regex mediaType(R"(^application/json(?:[ \t]*;[ \t]*charset=utf-8)?$)", std::regex::icase);
    const auto encoding = request.get_header_value("Content-Encoding");
    if (request.get_header_value_count("Content-Type") != 1 ||
        !std::regex_match(request.get_header_value("Content-Type"), mediaType) ||
        (!encoding.empty() && !CaseInsensitiveEquals(encoding, "identity"))) {
        throw Fault(415, "unsupported_media_type", "Send an application/json request using UTF-8.");
    }
    try {
        auto result = Json::parse(request.body, [](int depth, Json::parse_event_t, Json&) {
            if (depth > 24) throw Fault(400, "malformed_json", "The request must contain well-formed UTF-8 JSON.");
            return true;
        }, false);
        if (!result.is_discarded()) return result;
    } catch (const Json::exception&) {
    }
    throw Fault(400, "malformed_json", "The request must contain well-formed UTF-8 JSON.");
}

std::string GatewayAuthBearer(const httplib::Request& request) {
    try {
        return Bearer(request);
    } catch (const Fault&) {
        throw Fault(401, "unauthenticated", "A valid Auth API bearer is required.");
    }
}

void SendPublishedAuthReply(httplib::Response& response, httplib::Result reply, const std::string& operation) {
    if (!reply) throw Fault(502, "auth_upstream_unavailable", "The Auth API response is unavailable.");
    if (reply->get_header_value_count(PublishedAuth::OperationHeader) != 1 ||
        reply->get_header_value(PublishedAuth::OperationHeader) != operation) {
        constexpr std::array<int, 9> denied{400, 401, 403, 404, 405, 409, 415, 422, 429};
        if (std::find(denied.begin(), denied.end(), reply->status) != denied.end()) {
            throw Fault(reply->status, "auth_route_denied", "The Auth API rejected the published operation.");
        }
        throw Fault(502, "auth_operation_unbound", "The Auth API did not confirm the published operation.");
    }
    if ((reply->status < 200 || reply->status >= 300) && (reply->status < 400 || reply->status >= 500)) {
        throw Fault(502, "invalid_auth_response", "The Auth API response cannot be forwarded.");
    }

    auto type = reply->get_header_value("Content-Type");
    const auto encoding = reply->get_header_value("Content-Encoding");
    if (reply->get_header_value_count("Content-Encoding") > 1 ||
        (!encoding.empty() && !CaseInsensitiveEquals(encoding, "identity"))) {
        throw Fault(502, "invalid_auth_response", "The Auth API response encoding cannot be forwarded.");
    }
    const auto base = type.substr(0, type.find(';'));
    if (reply->get_header_value_count("Content-Type") > 1 || type.size() > 120 ||
        (!reply->body.empty() && !CaseInsensitiveEquals(base, "application/json") &&
         !CaseInsensitiveEquals(base, "application/problem+json") && !CaseInsensitiveEquals(base, "application/jose") &&
         !CaseInsensitiveEquals(base, "text/plain"))) {
        throw Fault(502, "invalid_auth_response", "The Auth API response type cannot be forwarded.");
    }

    response.status = reply->status;
    response.set_header("Cache-Control", "no-store");
    response.set_header("X-Content-Type-Options", "nosniff");
    response.set_header(PublishedAuth::OperationHeader, operation);
    if (response.status == 401) response.set_header("WWW-Authenticate", "Bearer");
    if (reply->body.empty()) return;
    response.set_content(std::move(reply->body), std::move(type));
}

void DispatchPublishedAuth(const std::string& origin, const httplib::Request& request,
                           httplib::Response& response, const PublishedAuth::Target& target,
                           const Catalog::Json& endpoint, const std::string& bearer) {
    httplib::Request outbound;
    outbound.path = target.backend;
    outbound.method = request.method;
    outbound.set_header("Accept", "application/json, application/jose, application/problem+json, text/plain");
    const auto operation = endpoint.at("operation").get<std::string>();
    outbound.set_header(PublishedAuth::OperationHeader, operation);
    if (!bearer.empty()) outbound.set_header("Authorization", "Bearer " + bearer);

    if (request.params.count("_method") != 0) throw Fault(400, "invalid_request", "Method overrides are unavailable.");
    if ((request.method == "GET" || request.method == "HEAD" || request.method == "OPTIONS") &&
        httplib::detail::has_framed_body(request)) {
        throw Fault(400, "invalid_request", "The operation does not accept a request body.");
    }
    bool holdsForDeviceApproval = false;
    if (!request.body.empty()) {
        const auto body = ParseInput(request);
        if (!body.is_object() || body.contains("_method")) {
            throw Fault(400, "invalid_request", "The operation requires a JSON object without a method override.");
        }
        if (request.method == "POST" && operation == "native-login.device-token" &&
            target.backend == "/api/v1/native-login/device-token") {
            const auto wait = body.find("wait_seconds");
            holdsForDeviceApproval = wait != body.end() && wait->is_number_integer() && *wait > 0 && *wait <= 20;
        }
        outbound.set_header("Content-Type", "application/json");
        outbound.body = request.body;
    }

    httplib::Client client(origin);
    ConfigureCatalogClient(client);
    if (holdsForDeviceApproval) client.set_read_timeout(std::chrono::seconds(23));
    client.set_max_timeout(std::chrono::milliseconds(holdsForDeviceApproval ? 24000 : 2500));
    client.set_payload_max_length(MaximumForwardedResponseBytes);
    client.set_path_encode(false);
    client.set_decompress(false);
    SendPublishedAuthReply(response, client.send(outbound), operation);
}

Json ReadDeploymentJson(const std::string& origin, const std::string& path, const std::string& bearer) {
    httplib::Client client(origin);
    ConfigureCatalogClient(client);
    client.set_max_timeout(std::chrono::seconds(2));
    httplib::Headers headers{{"Accept", "application/json"}};
    if (!bearer.empty()) headers.emplace("Authorization", "Bearer " + bearer);
    const auto reply = client.Get(path, headers);
    if (reply && reply->status >= 400 && reply->status < 500) {
        throw Fault(reply->status, "instance_request_denied", "The deployment instance rejected the request.");
    }
    return ParseCatalogResponse(reply);
}

void DispatchDeploymentRead(const std::string& origin, const std::string& path, const std::string& bearer,
                            httplib::Response& response) {
    SendJson(response, 200, ReadDeploymentJson(origin, path, bearer).dump());
}

void DispatchDeploymentCdnStatus(const std::string& origin, httplib::Response& response) {
    const auto health = ReadDeploymentJson(origin, "/v1/cdn/status", {});
    if (!health.is_object() || health.at("schema_version") != 1 || health.at("status") != "ready") {
        throw Catalog::InvalidCatalog();
    }
    Send(response, 200, {{"schema_version", 1}, {"status", "ready"}});
}

std::optional<std::string> DeploymentDiscoveryPath(const httplib::Request& request, bool allowDashboard) {
    constexpr std::string_view external = "/api/auth/v1/discovery/endpoints";
    if (request.path == "/" && request.target == "/") return DiscoveryPath;
    if (request.path == external) {
        const auto query = request.target.find('?');
        if (std::string_view(request.target).substr(0, query) != external || request.params.size() > (allowDashboard ? 3u : 2u)) {
            return std::nullopt;
        }
        std::string backend = DiscoveryPath;
        bool first = true;
        for (const auto& [name, value] : request.params) {
            if (request.params.count(name) != 1) return std::nullopt;
            const bool page = (name == "page" || name == "per_page") && !value.empty() && value.size() <= 4 &&
                std::all_of(value.begin(), value.end(), [](char c) { return c >= '0' && c <= '9'; });
            const bool dashboard = allowDashboard && name == "dashboard" && (value == "cdn" || value == "storage");
            if (!page && !dashboard) return std::nullopt;
            backend += std::string(first ? "?" : "&") + name + "=" + value;
            first = false;
        }
        return backend;
    }
    if (request.target != request.path || request.path.size() <= external.size() + 1 ||
        std::string_view(request.path).substr(0, external.size()) != external || request.path[external.size()] != '/') {
        return std::nullopt;
    }
    const auto operation = std::string_view(request.path).substr(external.size() + 1);
    if (operation.size() > 64 || !Catalog::IsLetterOrDigit(operation.front()) ||
        !std::all_of(operation.begin(), operation.end(), [](char c) {
            return Catalog::IsLetterOrDigit(c) || c == '-' || c == '_' || c == '.';
        })) return std::nullopt;
    return std::string(DiscoveryPath) + "/" + std::string(operation);
}

bool RequestHeadersExceedLimits(const httplib::Request& request) {
    std::size_t headerBytes = 0;
    for (const auto& [name, value] : request.headers) headerBytes += name.size() + value.size() + 4;
    return request.headers.size() > 64 || headerBytes > 8192;
}

HandlerResponse CheckRequest(const httplib::Request& request, httplib::Response& response) {
    if (request.path == "/" && (request.target == "/" || request.target.rfind("/?", 0) == 0)) {
        if (request.method == "GET" || request.method == "HEAD") return HandlerResponse::Unhandled;
        response.set_header("Allow", "GET, HEAD");
        SendFault(response, Fault(405, "method_not_allowed", "The endpoint requires a different HTTP method."));
        return HandlerResponse::Handled;
    }
    if (request.path.rfind(PublishedAuth::ExternalPrefix, 0) == 0 &&
        PublishedAuth::ParseTarget(request.target, request.path)) return HandlerResponse::Unhandled;
    const bool catalog = request.path == "/gateway/v1/schema" || request.path == "/gateway/v1/status" ||
        request.path == Infrastructure::Path;
    const bool execution = request.path == "/gateway/v1/query" || request.path == "/gateway/v1/command" ||
        request.path == Gateway::ProviderVerifyPath || request.path == Gateway::ProviderActionPath;
    if (request.target != request.path || (!catalog && !execution)) {
        SendFault(response, Fault(404, "unknown_route", "The endpoint does not exist."));
        return HandlerResponse::Handled;
    }
    if ((catalog && (request.method == "GET" || request.method == "HEAD")) ||
        (execution && request.method == "POST")) {
        return HandlerResponse::Unhandled;
    }
    response.set_header("Allow", catalog ? "GET, HEAD" : "POST");
    SendFault(response, Fault(405, "method_not_allowed", "The endpoint requires a different HTTP method."));
    return HandlerResponse::Handled;
}

class Runtime final : public Gateway::WorkloadGatewayRuntime {
public:
    Runtime(const std::string& descriptorPath, KeyForge::ICertificateProvider* certificates)
        : authority_(Environment("GATEWAY_AUTHORITY_URL"),
                     ReadCredential(Environment("INFRA_AUTHORITY_TOKEN_FILE")),
                     std::min(settings_.workers, std::size_t{32})),
          verify_([this](std::string_view bearer, std::string_view shard, std::string_view scope) {
              return authority_.Verify(bearer, shard, scope);
          }), primaryCatalogOrigin_(PrimaryCatalogOrigin()), localCatalogEntry_(LocalCatalogEntry(descriptorPath, catalogSelection_)),
          hostableCatalog_(Infrastructure::Load(descriptorPath)), authCatalog_(authority_.Origin()),
          deploymentRoutes_(Deployments::Load(Environment("GATEWAY_INSTANCE_ROUTES_FILE"), catalogSelection_.environment,
              catalogSelection_.deployment, Environment("GATEWAY_ALLOW_INTERNAL_HTTP") == "true")),
          deploymentPool_(deploymentRoutes_, primaryCatalogOrigin_, catalogSelection_),
          listener_(CreateConfiguredListener(certificates)), server_(*listener_) {
        if (!defaultHost_.empty() && (!Deployments::IsCanonicalHostname(defaultHost_) ||
            Deployments::IsBranchAuthority(defaultHost_) || deploymentRoutes_.sharedRoutes.count(defaultHost_) != 0)) {
            throw std::runtime_error("Invalid Gateway default hostname.");
        }
        if (shard_.size() > 128 || shard_.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._:-") != std::string::npos)
            throw std::runtime_error("Invalid GATEWAY_SHARD.");
        const auto role = Environment("GATEWAY_ROLE", "primary");
        if (role == "primary") state_.emplace(Environment("GATEWAY_STATE_DIRECTORY"));
        else if (role != "replica") throw std::runtime_error("Invalid GATEWAY_ROLE.");
        const auto workers = settings_.workers;
        const auto pending = settings_.pending;
        server_.new_task_queue = [workers, pending] {
            return new httplib::ThreadPool(std::min(workers, std::size_t{16}), workers, pending);
        };
        server_.set_socket_options([](socket_t socket) {
#ifdef _WIN32
            httplib::set_socket_opt(socket, SOL_SOCKET, SO_EXCLUSIVEADDRUSE, 1);
#else
            httplib::set_socket_opt(socket, SOL_SOCKET, SO_REUSEADDR, 1);
#endif
        });
        server_.set_payload_max_length(MaximumRequestBytes);
        server_.set_read_timeout(4);
        server_.set_write_timeout(4);
        server_.set_tcp_nodelay(true);
        server_.set_keep_alive_max_count(RequestsPerConnection);
        server_.set_keep_alive_timeout(settings_.idleSeconds);
        server_.set_pre_routing_handler([this](const auto& request, auto& response) {
            if (RequestHeadersExceedLimits(request)) {
                SendFault(response, Fault(431, "invalid_request", "The HTTP request headers exceed the limit."));
                return HandlerResponse::Handled;
            }
            if (request.get_header_value_count("Host") > 1) {
                SendFault(response, Fault(400, "invalid_request", "Supply a single request host."));
                return HandlerResponse::Handled;
            }
            if (const auto deployment = RouteDeploymentRequest(request, response, true)) {
                return *deployment;
            }
            if (!defaultHost_.empty()) {
                const auto authority = Deployments::NormalizeAuthority(request.get_header_value("Host"));
                if (authority != defaultHost_ && authority != defaultHostHttps_) {
                    SendFault(response, Fault(404, "unknown_route", "The endpoint does not exist at this host."));
                    return HandlerResponse::Handled;
                }
            }
            return CheckRequest(request, response);
        });
        server_.set_error_handler([](const auto&, auto& response) {
            if (!response.body.empty()) return;
            if (response.status == 413) {
                SendFault(response, Fault(413, "request_too_large", "The request exceeds the byte limit."));
            } else if (response.status == 415) {
                SendFault(response, Fault(415, "unsupported_media_type", "Send an application/json request using UTF-8."));
            } else {
                SendFault(response, Fault(response.status, "invalid_request", "The HTTP request is invalid."));
            }
        });
        server_.Get("/", [this](const auto& request, auto& response) {
            try {
                CheckCatalogSelection(request, catalogSelection_);
                ServeGatewayRead("/", response);
            } catch (const Fault& fault) {
                SendFault(response, fault);
            } catch (...) {
                SendFault(response, Fault(503, "catalog_unavailable", "The Primary public API catalog is unavailable."));
            }
        });
        server_.Get("/gateway/v1/status", [this](const auto&, auto& response) {
            ServeGatewayRead("/gateway/v1/status", response);
        });
        server_.Get("/gateway/v1/schema", [this](const auto&, auto& response) {
            ServeGatewayRead("/gateway/v1/schema", response);
        });
        server_.Get(Infrastructure::Path, [this](const auto&, auto& response) {
            if (hostableCatalog_.empty()) {
                SendFault(response, Fault(503, "infrastructure_catalog_unavailable", "The hostable infrastructure catalog is unavailable."));
                return;
            }
            SendJson(response, 200, hostableCatalog_);
        });
        server_.Post("/gateway/v1/query", [this](const auto& request, auto& response) {
            Execute("query", request, response);
        });
        server_.Post("/gateway/v1/command", [this](const auto& request, auto& response) {
            Execute("command", request, response);
        });
        const auto provider = [this](const auto& request, auto& response) {
            try {
                providerRouting_.Authorize(request.get_header_value_count("Authorization") == 1
                    ? request.get_header_value("Authorization") : std::string{});
                const auto input = ParseInput(request);
                Send(response, 200, request.path == Gateway::ProviderActionPath ? providerRouting_.Perform(input) : providerRouting_.Verify(input));
            } catch (const Fault& fault) {
                if (fault.status == 503) response.set_header("Retry-After", "2");
                SendFault(response, fault);
            } catch (...) {
                SendFault(response, Fault(503, "provider_unavailable", "The authentication provider is temporarily unavailable."));
            }
        };
        server_.Post(Gateway::ProviderVerifyPath, provider);
        server_.Post(Gateway::ProviderActionPath, provider);

        if (publishedAuthRouting_) {
            const auto proxy = [this](const auto& request, auto& response) {
                if (!RouteDeploymentRequest(request, response, false)) {
                    ExecutePublishedAuth(request, response, authority_.Origin());
                }
            };
            constexpr auto pattern = R"(/api/auth/v1/.+)";
            server_.Get(pattern, proxy);
            server_.Post(pattern, proxy);
            server_.Put(pattern, proxy);
            server_.Patch(pattern, proxy);
            server_.Delete(pattern, proxy);
            server_.Options(pattern, proxy);
        }

        if (!server_.bind_to_port(Environment("GATEWAY_BIND_ADDRESS", "127.0.0.1"),
                                  IntegerSetting("GATEWAY_PORT", "8090", 1, 65535))) {
            throw std::runtime_error("Gateway listen address is unavailable.");
        }
        worker_ = std::thread([this] { server_.listen_after_bind(); });
        server_.wait_until_ready();
    }

    ~Runtime() override {
        server_.stop();
        if (worker_.joinable()) worker_.join();
    }

    bool IsReady() const override { return server_.is_running(); }

private:
    std::optional<HandlerResponse> RouteDeploymentRequest(const httplib::Request& request, httplib::Response& response,
                                                          bool beforeBody) {
        auto authority = Deployments::NormalizeAuthority(request.get_header_value("Host"));
        const auto hostname = Deployments::Hostname(authority);
        const auto shared = deploymentRoutes_.sharedRoutes.find(hostname);
        const bool branch = Deployments::IsBranchAuthority(authority);
        if (shared == deploymentRoutes_.sharedRoutes.end() && !branch) return std::nullopt;

        // cpp-httplib reads the body between pre-routing and the published Auth handler.
        if (beforeBody && publishedAuthRouting_ &&
            Catalog::IsOneOf(request.method, {"POST", "PUT", "PATCH", "DELETE"}) &&
            httplib::detail::has_framed_body(request) &&
            PublishedAuth::ParseTarget(request.target, request.path)) return HandlerResponse::Unhandled;

        if (shared != deploymentRoutes_.sharedRoutes.end()) {
            const auto port = std::string_view(authority).substr(hostname.size());
            ExecuteSharedDeployment(shared->second, port, request, response);
        } else {
            ExecuteDeployment(std::move(authority), request, response);
        }
        return HandlerResponse::Handled;
    }

    bool IsAllowedDeploymentPort(std::string_view port) const {
        return port.empty() || port == ":443" ||
            (!instanceDevHttpPort_.empty() && port.substr(0, 1) == ":" && port.substr(1) == instanceDevHttpPort_);
    }

    void ExecuteDeployment(std::string authority, const httplib::Request& request, httplib::Response& response) {
        try {
            const auto delimiter = authority.find(':');
            if (delimiter != std::string::npos && IsAllowedDeploymentPort(std::string_view(authority).substr(delimiter))) {
                authority.resize(delimiter);
            }
            if (const auto command = deploymentRoutes_.commands.find(authority);
                command != deploymentRoutes_.commands.end()) {
                const auto bearer = GatewayAuthBearer(request);
                if (!authority_.VerifyDeployment(bearer, command->second.instance, {"development", "testing"}))
                    throw Fault(403, "instance_access_forbidden", "The local deployment requires a gateway bypass grant.");
                // Never replay writes or transfer query parameters or tokens to a different origin.
                if ((request.method != "GET" && request.method != "HEAD") || request.target != "/")
                    throw Fault(400, "invalid_command_request", "Open the local command host at / with GET or HEAD.");
                response.set_header("Cache-Control", "private, no-store");
                response.set_header("Referrer-Policy", "no-referrer");
                response.set_header("Location", "https://" + command->second.hostname + "/");
                response.status = 302;
                return;
            }
            const auto instance = deploymentRoutes_.instances.find(authority);
            if (instance == deploymentRoutes_.instances.end()) {
                throw Fault(404, "unknown_instance", "The instance is not registered at this host.");
            }
            const auto bearer = GatewayAuthBearer(request);
            if (!authority_.VerifyDeployment(bearer, instance->second, catalogSelection_)) {
                throw Fault(403, "instance_access_forbidden", "The selected deployment requires a gateway bypass grant.");
            }
            DispatchDeployment(instance->second, request, response, &bearer);
        } catch (const Fault& fault) {
            SendFault(response, fault);
        } catch (...) {
            SendFault(response, Fault(503, "instance_unavailable", "The deployment instance or its authorization service is unavailable."));
        }
    }

    void ExecuteSharedDeployment(const Deployments::SharedRoute& route, std::string_view port,
                                 const httplib::Request& request, httplib::Response& response) {
        if (!route.inScope || !IsAllowedDeploymentPort(port)) {
            SendFault(response, Fault(404, "unknown_route", "The deployment has no published route at this host."));
            return;
        }
        auto target = deploymentPool_.Select(route);
        if (!target) {
            SendFault(response, Fault(503, "instance_unavailable", "No healthy instance is available for this deployment."));
            return;
        }
        try {
            DispatchDeployment(target->target, request, response, nullptr);
        } catch (const Fault& fault) {
            SendFault(response, fault);
        } catch (...) {
            SendFault(response, Fault(503, "instance_unavailable", "The selected deployment instance is unavailable."));
        }
        target->failed = response.status >= 500;
        if (target->failed) deploymentPool_.RecordUpstreamFailure();
    }

    void DispatchDeployment(const Deployments::Instance& target, const httplib::Request& request,
                            httplib::Response& response, const std::string* branchBearer) {
        const bool read = (request.method == "GET" || request.method == "HEAD") && !httplib::detail::has_framed_body(request);
        const auto surface = target.service.surface;
        if (surface == Deployments::Surface::Auth && publishedAuthRouting_) {
            if (const auto discovery = read ? DeploymentDiscoveryPath(request, !branchBearer) : std::nullopt) {
                const auto bearer = branchBearer ? *branchBearer :
                    request.get_header_value_count("Authorization") > 0 ? GatewayAuthBearer(request) : std::string{};
                DispatchDeploymentRead(target.upstream, *discovery, bearer, response);
                if (!branchBearer) response.set_header("Vary", "Authorization");
            } else {
                ExecutePublishedAuth(request, response, target.upstream);
            }
            return;
        }
        if (read && request.path == request.target) {
            if (surface == Deployments::Surface::Cdn && (request.path == "/" || request.path == "/api/cdn/v1/status")) {
                DispatchDeploymentCdnStatus(target.upstream, response);
                return;
            }
            if (surface == Deployments::Surface::Primary && (request.path == "/" || request.path == "/status")) {
                DispatchDeploymentRead(target.upstream, "/status", {}, response);
                return;
            }
            if (surface == Deployments::Surface::Gateway &&
                (request.path == "/" || request.path == "/gateway/v1/status" || request.path == "/gateway/v1/schema")) {
                if (target.upstream == "http://gateway-runtime:8090") {
                    ServeGatewayRead(request.path, response);
                } else {
                    DispatchDeploymentRead(target.upstream, request.path, {}, response);
                }
                return;
            }
        }
        throw Fault(404, "unknown_route", "The instance has no published route at this path.");
    }

    void ServeGatewayRead(std::string_view path, httplib::Response& response) {
        if (path == "/gateway/v1/status") {
            if (!shard_.empty()) {
                response.set_header("X-Nova-Gateway-Role", state_ ? "primary" : "replica");
                response.set_header("X-Nova-Environment", catalogSelection_.environment);
                response.set_header("X-Nova-Deployment", catalogSelection_.deployment);
                response.set_header("X-Nova-Shard", shard_);
            }
            auto ready = Json{{"version", Gateway::Version}, {"schema_version", Gateway::SchemaVersion}, {"status", "ready"}};
            if (!deploymentRoutes_.sharedRoutes.empty()) ready["routing"] = deploymentPool_.Metrics();
            Send(response, 200, ready);
        } else if (path == "/gateway/v1/schema") {
            static const auto catalog = Gateway::MappingRegistry().dump();
            SendJson(response, 200, catalog);
        } else {
            SendJson(response, 200, FetchPublicCatalog(primaryCatalogOrigin_, localCatalogEntry_, authCatalog_, catalogSelection_));
        }
    }

    void ExecutePublishedAuth(const httplib::Request& request, httplib::Response& response,
                              const std::string& origin) {
        try {
            const auto target = PublishedAuth::ParseTarget(request.target, request.path);
            if (!target) throw Fault(404, "unknown_route", "The endpoint does not exist.");

            const auto bearer = request.get_header_value_count("Authorization") == 0
                ? std::string{} : GatewayAuthBearer(request);
            const auto path = target->backend.substr(0, target->backend.find('?'));
            httplib::Client client(origin);
            ConfigureCatalogClient(client);
            client.set_max_timeout(AuthorizedDiscoveryDeadline);
            httplib::Headers headers{{"Accept", "application/json"}};
            if (!bearer.empty()) headers.emplace("Authorization", "Bearer " + bearer);
            authority_.AuthorizeDiscovery(origin, headers);
            const auto reply = client.Get(std::string(DiscoveryPath) + "/resolve",
                                          httplib::Params{{"method", request.method}, {"path", path}}, headers);
            if (reply && (reply->status == 401 || reply->status == 403 || reply->status == 404 || reply->status == 405)) {
                if (reply->status == 405 && reply->has_header("Allow")) {
                    response.set_header("Allow", reply->get_header_value("Allow"));
                }
                throw Fault(reply->status, "auth_route_denied", "The Auth API rejected the published operation.");
            }
            const auto document = ParseCatalogResponse(reply);
            if (document.at("route_binding") != 1 || !document.at("forward_bearer").is_boolean()) {
                throw Catalog::InvalidCatalog();
            }
            const auto endpoint = Catalog::Endpoint(document.at("data"));
            if (!PublishedAuth::Resolve(Json::array({endpoint}), request.method, target->path).endpoint) {
                throw Catalog::InvalidCatalog();
            }
            const auto forward = document.at("forward_bearer").get<bool>();
            if ((forward && bearer.empty()) || (!forward && endpoint.at("authentication") == "required")) {
                throw Fault(401, "unauthenticated", "A valid Auth API bearer is required.");
            }
            DispatchPublishedAuth(origin, request, response, *target, endpoint, forward ? bearer : std::string{});
        } catch (const Fault& fault) {
            SendFault(response, fault);
        } catch (...) {
            SendFault(response, Fault(503, "auth_discovery_unavailable", "The Auth API publication is unavailable."));
        }
    }

    void Execute(std::string_view surface, const httplib::Request& request, httplib::Response& response) {
        try {
            const auto token = Bearer(request);
            if (!state_) throw Fault(503, "primary_required", "Workload state is served by the primary gateway.");
            Send(response, 200, Gateway::ExecuteCall(surface, ParseInput(request), token, verify_, *state_));
        } catch (const Fault& fault) {
            SendFault(response, fault);
        } catch (...) {
            SendFault(response, Fault(503, "state_unavailable", "Workload configuration state is unavailable."));
        }
    }

    const HttpSettings settings_;
    std::optional<Gateway::StateStore> state_;
    AuthorityVerifier authority_;
    Gateway::WorkloadVerifier verify_;
    const std::string shard_ = Environment("GATEWAY_SHARD");
    const CatalogSelection catalogSelection_ = ConfiguredCatalogSelection();
    const std::string instanceDevHttpPort_ = InstanceDevHttpPort(catalogSelection_);
    const std::string primaryCatalogOrigin_;
    const Catalog::Json localCatalogEntry_;
    const std::string hostableCatalog_;
    AuthCatalogDiscovery authCatalog_;
    const Deployments::Registry deploymentRoutes_;
    DeploymentPool deploymentPool_;
    Gateway::ProviderRouting providerRouting_;
    const std::string defaultHost_ = Environment("GATEWAY_DEFAULT_HOST");
    const std::string defaultHostHttps_ = defaultHost_ + ":443";
    const bool publishedAuthRouting_ = Environment("GATEWAY_AUTH_PUBLISHED_ROUTING_ENABLED") == "1";
    std::unique_ptr<httplib::Server> CreateConfiguredListener(KeyForge::ICertificateProvider* certificates) const {
        const auto scope = Environment("GATEWAY_TLS_SCOPE");
        const auto cert = Environment("GATEWAY_TLS_CERT_FILE");
        const auto key = Environment("GATEWAY_TLS_KEY_FILE");
        if (scope.empty()) return Gateway::CreateListener(cert, key);
        if (!certificates || (scope != "internal" && scope != "public") || !cert.empty() || !key.empty() ||
            !Deployments::IsCanonicalHostname(defaultHost_) || Deployments::IsBranchAuthority(defaultHost_) ||
            deploymentRoutes_.sharedRoutes.count(defaultHost_))
            throw std::runtime_error("Gateway managed TLS requires KeyForge, a valid scope and an exclusive default hostname.");
        const auto files = certificates->EnsureCertificate(scope, defaultHost_);
        if (files.chain.empty() || files.key.empty()) throw std::runtime_error("Missing KeyForge TLS material.");
        return Gateway::CreateListener(files.chain, files.key);
    }
    std::unique_ptr<httplib::Server> listener_;
    httplib::Server& server_;
    std::thread worker_;
};

} // namespace

std::unique_ptr<Gateway::WorkloadGatewayRuntime> Gateway::StartWorkloadGateway(const std::string& descriptorPath,
    KeyForge::ICertificateProvider* certificates) {
    auto runtime = std::make_unique<Runtime>(descriptorPath, certificates);
    if (!runtime->IsReady()) throw std::runtime_error("Gateway listener could not start.");
    return runtime;
}
