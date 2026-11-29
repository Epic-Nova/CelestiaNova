#include "ProviderPlacement.h"
#include "AuthHealthSnapshot.h"

#include <httplib.h>
#include <openssl/crypto.h>

#include <algorithm>
#include <atomic>
#include <charconv>
#include <chrono>
#include <condition_variable>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <map>
#include <mutex>
#include <regex>
#include <set>
#include <stdexcept>
#include <string_view>
#include <thread>
#include <vector>

namespace AuthenticationProviders {
namespace {

using Json = nlohmann::json;
using namespace std::chrono_literals;
using Clock = std::chrono::steady_clock;
using WallClock = std::chrono::system_clock;

constexpr auto EnsurePath = "/providers/v1/ensure";
constexpr auto HostEnsurePath = "/providers-host/v1/ensure";
constexpr auto RequiredCapability = "authproviders.php84";
constexpr std::size_t MaxRegistryBytes = 65536;
constexpr std::size_t MaxRosterBytes = 16384;

std::string Env(const char* name, const char* fallback = "") {
    const auto* value = std::getenv(name);
    return value ? value : fallback;
}

bool LocalTestMode() {
    return Env("CELESTIA_LOCAL_INTEGRATION") == "1" && Env("CELESTIA_LOCAL_TEST_MODE") == "1";
}

bool IsProviderId(std::string_view value) {
    return value == "com.epicnova.authentication_provider.password" ||
        value == "com.epicnova.authentication_provider.totp";
}

bool IsNodeId(const std::string& value) {
    static const std::regex pattern(R"(^[A-Za-z0-9._:-]{1,128}$)");
    return std::regex_match(value, pattern);
}

bool IsHttpsOrigin(const std::string& value) {
    static const std::regex pattern(R"(^https://(?:[A-Za-z0-9][A-Za-z0-9.-]{0,252}|\[[0-9A-Fa-f:]{2,39}\])(?::([0-9]{1,5}))?$)");
    std::smatch match;
    return std::regex_match(value, match, pattern) && (!match[1].matched ||
        (std::stoi(match[1].str()) >= 1 && std::stoi(match[1].str()) <= 65535));
}

bool IsToken(const std::string& value) {
    static const std::regex pattern(R"(^[A-Za-z0-9_-]{43}$)");
    return std::regex_match(value, pattern);
}

std::string ReadFile(const std::string& value, std::size_t limit) {
    const auto path = std::filesystem::u8path(value);
    if (!path.is_absolute() || !std::filesystem::is_regular_file(std::filesystem::symlink_status(path))) {
        throw std::runtime_error("Expected an absolute operator-managed regular file.");
    }

    std::ifstream input(path, std::ios::binary);
    std::string contents(limit + 1, '\0');
    input.read(contents.data(), static_cast<std::streamsize>(contents.size()));
    const auto size = static_cast<std::size_t>(input.gcount());
    if (input.bad() || !input.eof() || size == 0 || size > limit) {
        throw std::runtime_error("An operator-managed file is unavailable or exceeds its size limit.");
    }
    contents.resize(size);
    return contents;
}

std::string ReadToken(const std::string& path) {
    auto token = ReadFile(path, 45);
    if (!token.empty() && token.back() == '\n') token.pop_back();
    if (!token.empty() && token.back() == '\r') token.pop_back();
    if (!IsToken(token)) throw std::runtime_error("Invalid provider service credential.");
    return token;
}

Json Parse(std::string_view data) {
    return Json::parse(data, [](int depth, Json::parse_event_t, Json&) {
        if (depth > 8) throw std::runtime_error("Provider JSON exceeds its depth limit.");
        return true;
    });
}

struct Host {
    std::string origin;
    std::string token;
    std::string caFile;
};

struct Package {
    std::string provider;
    std::string version;
    std::string sha;
    std::vector<std::string> hosts;
};

struct Config {
    std::map<std::string, Host> hosts;
    std::map<std::string, Package> packages;
    std::string credential;
    std::string bind;
    std::string cert;
    std::string key;
    int port = 0;
};

Config LoadConfig(const std::string& path) {
    const auto manifest = Parse(ReadFile(path, MaxRosterBytes));
    if (manifest.at("schema_version") != 1 || !manifest.at("hosts").is_array() ||
        !manifest.at("packages").is_array() || manifest.at("hosts").size() > 8 ||
        manifest.at("packages").size() > 2 || manifest.at("hosts").empty() || manifest.at("packages").empty()) {
        throw std::runtime_error("Invalid auth provider placement manifest.");
    }

    const auto primary = Env("CELESTIA_PROVIDER_PRIMARY_NODE_ID");
    if (!IsNodeId(primary)) throw std::runtime_error("An explicit Primary node ID is required.");

    Config config;
    config.credential = ReadToken(Env("CELESTIA_PROVIDER_PRIMARY_TOKEN_FILE"));
    config.bind = Env("CELESTIA_PROVIDER_PRIMARY_BIND", "127.0.0.1");
    config.cert = Env("CELESTIA_PROVIDER_PRIMARY_TLS_CERT");
    config.key = Env("CELESTIA_PROVIDER_PRIMARY_TLS_KEY");
    if (config.cert.empty() != config.key.empty() ||
        (config.cert.empty() && config.bind != "127.0.0.1" && !LocalTestMode())) {
        throw std::runtime_error("The Provider Primary private listener requires TLS.");
    }
    const auto port = Env("CELESTIA_PROVIDER_PRIMARY_PORT", "8093");
    const auto result = std::from_chars(port.data(), port.data() + port.size(), config.port);
    if (result.ec != std::errc{} || result.ptr != port.data() + port.size() ||
        config.port < 1 || config.port > 65535) throw std::runtime_error("Invalid provider listener port.");

    const auto origin = Env("CELESTIA_PROVIDER_PRIMARY_ORIGIN");
    if ((!origin.empty() && !IsHttpsOrigin(origin)) &&
        !(LocalTestMode() && origin == "http://celestia-primary:8093")) {
        throw std::runtime_error("Invalid Primary service origin.");
    }
    std::set<std::string> origins;
    std::set<std::string> credentials{config.credential};
    for (const auto& entry : manifest.at("hosts")) {
        const auto id = entry.at("host_id").get<std::string>();
        auto url = entry.at("origin").get<std::string>();
        auto caFile = entry.value("ca_file", "");
        if (!IsNodeId(id) || id == primary || url == origin ||
            !(IsHttpsOrigin(url) || (LocalTestMode() && url == "http://provider-host:8094")) ||
            (!LocalTestMode() && AuthenticationHealth::IsLocalBase(url)) || !origins.insert(url).second) {
            throw std::runtime_error("A provider host must be a distinct approved HTTPS peer.");
        }
        if (!caFile.empty()) {
            const auto path = std::filesystem::u8path(caFile);
            if (!path.is_absolute() || !std::filesystem::is_regular_file(std::filesystem::symlink_status(path))) {
                throw std::runtime_error("Invalid provider host CA file.");
            }
        }
        auto token = ReadToken(entry.at("token_file").get<std::string>());
        if (!credentials.insert(token).second || !config.hosts.emplace(id, Host{
            std::move(url), std::move(token), std::move(caFile)}).second) {
            throw std::runtime_error("Provider hosts require unique IDs and independent credentials.");
        }
    }

    static const std::regex version(R"(^[0-9]{1,8}\.[0-9]{1,8}\.[0-9]{1,8}(?:-[A-Za-z0-9][A-Za-z0-9.-]{0,47})?$)");
    static const std::regex digest(R"(^[0-9a-f]{64}$)");
    for (const auto& entry : manifest.at("packages")) {
        Package package{entry.at("provider_id").get<std::string>(), entry.at("version").get<std::string>(),
            entry.at("sha256").get<std::string>(), entry.at("hosts").get<std::vector<std::string>>()};
        if (!IsProviderId(package.provider) || !std::regex_match(package.version, version) ||
            !std::regex_match(package.sha, digest) || package.hosts.empty() || package.hosts.size() > 2) {
            throw std::runtime_error("Invalid approved provider package.");
        }

        std::set<std::string> eligible;
        for (const auto& host : package.hosts) {
            if (config.hosts.count(host) != 1 || !eligible.insert(host).second) {
                throw std::runtime_error("The package references an unknown or repeated provider host.");
            }
        }
        auto id = package.provider;
        if (!config.packages.emplace(std::move(id), std::move(package)).second) {
            throw std::runtime_error("The placement manifest repeats an approved provider.");
        }
    }

    return config;
}

using Members = std::map<std::string, WallClock::time_point>;

Members ReadMembers(const Config& config, const std::optional<std::string>& body) {
    if (!body || body->size() > MaxRegistryBytes) return {};
    const auto document = Parse(*body);
    const auto& entries = document.at("instances");
    if (!entries.is_array() || entries.size() > 512) return {};

    const auto now = WallClock::now();
    std::set<std::string> seen;
    Members result;
    for (const auto& row : entries) {
        const auto id = row.at("instance_id").get<std::string>();
        if (config.hosts.count(id) != 1) continue;
        if (!seen.insert(id).second) return {};
        if (row.at("health") != "healthy") continue;
        const auto& capabilities = row.at("capabilities");
        if (!capabilities.is_array() || capabilities.size() > 128 ||
            std::find(capabilities.begin(), capabilities.end(), RequiredCapability) == capabilities.end()) continue;
        const auto expiry = AuthenticationHealth::ParseTimestamp(row.at("expires_at"));
        if (expiry && *expiry > now && *expiry - now <= 180s) result.emplace(id, *expiry);
    }
    return result;
}

enum class State { Unavailable, Initializing, Ready };

State EnsureHost(const Host& host, const Package& package) {
    try {
        httplib::Client client(host.origin);
        if (!client.is_valid()) return State::Unavailable;
        client.enable_server_certificate_verification(true);
        client.enable_server_hostname_verification(true);
        if (!host.caFile.empty()) client.set_ca_cert_path(host.caFile);
        client.set_follow_location(false);
        client.set_connection_timeout(0, 500000);
        client.set_read_timeout(1);
        client.set_write_timeout(1);
        client.set_max_timeout(1s);
        client.set_payload_max_length(1024);

        const auto body = Json{{"provider_id", package.provider}, {"version", package.version},
            {"sha256", package.sha}}.dump();
        const httplib::Headers headers{{"Authorization", "Bearer " + host.token}, {"Accept", "application/json"}};
        const auto response = client.Post(HostEnsurePath, headers, body, "application/json");
        if (!response || (response->status != 200 && response->status != 503)) return State::Unavailable;
        const auto reply = Parse(response->body);
        if (!reply.is_object() || reply.size() != 1) return State::Unavailable;
        const auto& state = reply.at("state");
        if (response->status == 200 && state == "ready") return State::Ready;
        if (response->status == 503 && state == "initializing") return State::Initializing;
    } catch (const std::exception&) {
        return State::Unavailable;
    }
    return State::Unavailable;
}

void Reply(httplib::Response& response, int code, const Json& body) {
    response.status = code;
    response.set_content(body.dump(), "application/json");
}

class Runtime final : public Placement {
public:
    Runtime(Config config, RegistryFetch fetch)
        : config_(std::move(config)), fetch_(std::move(fetch)) {
        for (const auto& entry : config_.packages) slots_.try_emplace(entry.first);

        if (config_.cert.empty()) server_ = std::make_unique<httplib::Server>();
        else server_ = std::make_unique<httplib::SSLServer>(config_.cert.c_str(), config_.key.c_str());
        if (!server_->is_valid()) throw std::runtime_error("The Provider Primary listener could not initialize.");

        server_->new_task_queue = [] { return new httplib::ThreadPool(4, 4, 16); };
        server_->set_keep_alive_max_count(1);
        server_->set_read_timeout(2);
        server_->set_write_timeout(2);
        server_->set_payload_max_length(1024);
        server_->set_default_headers({{"Cache-Control", "no-store"}});
        server_->Post(EnsurePath, [this](const auto& request, auto& response) { Ensure(request, response); });
        if (!server_->bind_to_port(config_.bind, config_.port)) {
            throw std::runtime_error("The Provider Primary listener could not bind.");
        }

        try {
            listener_ = std::thread([this] { server_->listen_after_bind(); });
            server_->wait_until_ready();
            refresh_ = std::thread([this] { Refresh(); });
        } catch (...) {
            Stop();
            throw;
        }
    }

    ~Runtime() override { Stop(); }
    bool IsListening() const override { return server_->is_running(); }

private:
    struct Slot {
        std::mutex lock;
        std::string assigned;
    };

    void Stop() {
        server_->stop();
        {
            std::lock_guard<std::mutex> lock(membersMutex_);
            stopping_ = true;
            membershipChanged_.notify_all();
        }
        if (listener_.joinable()) listener_.join();
        if (refresh_.joinable()) refresh_.join();
    }

    void Refresh() {
        std::unique_lock<std::mutex> lock(membersMutex_);
        while (!stopping_) {
            pollCompleted_ = false;
            lock.unlock();
            const auto called = std::make_shared<std::atomic<bool>>(false);
            const auto complete = [this, called](std::optional<std::string> body) {
                if (called->exchange(true)) return;
                CompleteRefresh(body);
            };
            try { fetch_(complete); }
            catch (const std::exception&) { complete(std::nullopt); }
            lock.lock();
            membershipChanged_.wait(lock, [this] { return pollCompleted_; });
            membershipChanged_.wait_for(lock, 10s, [this] { return stopping_; });
        }
    }

    void CompleteRefresh(const std::optional<std::string>& body) {
        Members members;
        try { members = ReadMembers(config_, body); }
        catch (const std::exception&) {}
        std::lock_guard<std::mutex> lock(membersMutex_);
        members_ = std::move(members);
        membersValidUntil_ = Clock::now() + 15s;
        pollCompleted_ = true;
        membershipChanged_.notify_all();
    }

    bool IsEligible(const std::string& host) {
        std::lock_guard<std::mutex> lock(membersMutex_);
        const auto found = members_.find(host);
        return !stopping_ && Clock::now() < membersValidUntil_ &&
            found != members_.end() && WallClock::now() < found->second;
    }

    void Ensure(const httplib::Request& request, httplib::Response& response) {
        constexpr std::string_view prefix = "Bearer ";
        const auto header = request.get_header_value("Authorization");
        if (request.get_header_value_count("Authorization") != 1 ||
            std::string_view(header).substr(0, prefix.size()) != prefix ||
            header.size() != prefix.size() + config_.credential.size() ||
            CRYPTO_memcmp(header.data() + prefix.size(), config_.credential.data(), config_.credential.size()) != 0) {
            Reply(response, 401, {{"error", "providers.unauthenticated"}});
            return;
        }

        const auto contentType = request.get_header_value("Content-Type");
        if (request.get_header_value_count("Content-Type") != 1 ||
            (contentType != "application/json" && contentType.rfind("application/json;", 0) != 0)) {
            Reply(response, 415, {{"error", "providers.json_required"}});
            return;
        }

        std::string id;
        try {
            const auto body = Parse(request.body);
            if (!body.is_object() || body.size() != 1) throw std::runtime_error("Invalid request");
            id = body.at("provider_id").get<std::string>();
        } catch (const std::exception&) {
            Reply(response, 400, {{"error", "providers.invalid_request"}});
            return;
        }

        const auto package = config_.packages.find(id);
        if (package == config_.packages.end()) {
            Reply(response, 404, {{"error", "providers.not_approved"}});
            return;
        }

        auto& slot = slots_.at(id);
        std::unique_lock<std::mutex> lock(slot.lock, std::try_to_lock);
        if (!lock.owns_lock()) {
            Reply(response, 503, {{"state", "initializing"}});
            return;
        }

        const auto& approval = package->second;
        auto candidates = approval.hosts;
        if (!slot.assigned.empty() && candidates.front() != slot.assigned) {
            std::rotate(candidates.begin(), std::find(candidates.begin(), candidates.end(), slot.assigned), candidates.end());
        }
        slot.assigned.clear();
        for (const auto& host : candidates) {
            if (!IsEligible(host)) continue;
            const auto state = EnsureHost(config_.hosts.at(host), approval);
            if (!IsEligible(host)) continue;
            if (state == State::Ready) {
                slot.assigned = host;
                Reply(response, 200, {{"state", "ready"}, {"host_id", host}, {"provider_id", approval.provider},
                    {"version", approval.version}, {"sha256", approval.sha}});
                return;
            }
            if (state == State::Initializing) {
                slot.assigned = host;
                response.set_header("Retry-After", "1");
                Reply(response, 503, {{"state", "initializing"}});
                return;
            }
        }

        Reply(response, 503, {{"state", "unavailable"}});
    }

    const Config config_;
    const RegistryFetch fetch_;
    std::map<std::string, Slot> slots_;
    std::mutex membersMutex_;
    std::condition_variable membershipChanged_;
    Members members_;
    Clock::time_point membersValidUntil_{};
    bool pollCompleted_ = false;
    bool stopping_ = false;
    std::unique_ptr<httplib::Server> server_;
    std::thread listener_;
    std::thread refresh_;
};

} // namespace

std::unique_ptr<Placement> StartPlacement(RegistryFetch fetch) {
    const auto manifest = Env("CELESTIA_PROVIDER_HOSTS_FILE");
    if (manifest.empty()) return nullptr;
    if (!fetch) throw std::runtime_error("The provider placement registry is unavailable.");
    return std::make_unique<Runtime>(LoadConfig(manifest), std::move(fetch));
}

} // namespace AuthenticationProviders
