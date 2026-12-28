#include "WorkloadService.h"

#include "httplib.h"
#include "WorkloadStore.h"

#include <algorithm>
#include <atomic>
#include <charconv>
#include <cctype>
#include <chrono>
#include <cstdlib>
#include <map>
#include <optional>
#include <regex>
#include <string_view>
#include <thread>

namespace KeyForge {
namespace {

using namespace Workload;

constexpr std::string_view EnvironmentEndpoint = "http://auth-api:8080";
constexpr std::size_t AuthorityResponseLimit = 4096;
constexpr std::size_t MaximumRequestLength = 32768;
constexpr std::int64_t MaximumSafeInteger = 9007199254740991LL;

std::string Environment(const char* key, const char* fallback = "") {
    const char* value = std::getenv(key);
    return value && *value ? value : fallback;
}

std::string Trim(std::string text) {
    const auto start = text.find_first_not_of(" \r\n\t");
    if (start == std::string::npos) return {};
    return text.substr(start, text.find_last_not_of(" \r\n\t") - start + 1);
}

bool IsToken(std::string_view token) {
    return token.size() == 43 && token.find_first_not_of("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_") == std::string_view::npos;
}

std::string ReadCredential(const char* variable) {
    auto token = Trim(ReadBoundedFile(Environment(variable), 64));
    if (!IsToken(token)) throw std::runtime_error("Invalid KeyForge service credential");
    return token;
}

std::string NormalizeIp(std::string address) {
    if (address.empty() || address.size() > INET6_ADDRSTRLEN) return {};
    std::transform(address.begin(), address.end(), address.begin(), [](unsigned char value) { return static_cast<char>(std::tolower(value)); });
    in_addr ipv4{};
    in6_addr ipv6{};
    char canonical[INET6_ADDRSTRLEN]{};
    if (inet_pton(AF_INET, address.c_str(), &ipv4) == 1 && inet_ntop(AF_INET, &ipv4, canonical, sizeof(canonical))) return canonical;
    if (inet_pton(AF_INET6, address.c_str(), &ipv6) != 1) return {};
    if (IN6_IS_ADDR_V4MAPPED(&ipv6) && inet_ntop(AF_INET, ipv6.s6_addr + 12, canonical, sizeof(canonical))) return canonical;
    return inet_ntop(AF_INET6, &ipv6, canonical, sizeof(canonical)) ? canonical : "";
}

std::string String(const Json& obj, const char* key) {
    const auto found = obj.find(key);
    return found != obj.end() && found->is_string() ? found->get<std::string>() : std::string{};
}

bool ContainsString(const Json& obj, const char* key, std::string_view value) {
    const auto found = obj.find(key);
    return found != obj.end() && found->is_array()
        && std::any_of(found->begin(), found->end(), [&](const Json& element) {
            return element.is_string() && element.get_ref<const std::string&>() == value;
        });
}

Json ParseBounded(const std::string& body) {
    return Json::parse(body, [](int depth, Json::parse_event_t, Json&) {
        if (depth > 48) throw std::invalid_argument("Excessive JSON nesting");
        return true;
    });
}

void Respond(httplib::Response& response, int status, const Json& value) {
    response.status = status;
    response.set_content(value.dump(), "application/json");
}

void Error(httplib::Response& response, int status, const char* code) {
    Respond(response, status, {{"error", code}});
}

struct Permit {
    explicit Permit(std::atomic<unsigned int>& inFlight) : InFlight(inFlight), Accepted(inFlight.fetch_add(1) < 4) {}
    ~Permit() { InFlight.fetch_sub(1); }
    std::atomic<unsigned int>& InFlight;
    bool Accepted;
};

struct Verification {
    std::string Instance;
    std::string Kid;
    bool HasScope = false;
};

class ProfileVerifier {
public:
    explicit ProfileVerifier(std::string endpoint)
        : Endpoint_(std::move(endpoint)), ServiceToken_(ReadCredential("KEYFORGE_WORKLOAD_AUTHORITY_TOKEN_FILE")),
          Issuer_(Environment("KEYFORGE_WORKLOAD_ISSUER", "auth.epicnova.net")) {
        static const std::regex tlsOrigin(R"(^https://([A-Za-z0-9.-]+|\[[0-9A-Fa-f:]+\])(:[0-9]{1,5})?$)");
        const bool local = Endpoint_ == EnvironmentEndpoint && Environment("KEYFORGE_WORKLOAD_ALLOW_INTERNAL_HTTP") == "true";
        if (!local && !std::regex_match(Endpoint_, tlsOrigin)) throw std::runtime_error("Invalid KeyForge verification origin");
        const auto jwks = ParseBounded(ReadBoundedFile(Environment("KEYFORGE_WORKLOAD_JWKS_FILE"), 32768));
        const auto& keys = jwks.at("keys");
        if (!keys.is_array() || keys.empty() || keys.size() > 32) throw std::runtime_error("No workload keys configured");
        for (const auto& jwk : keys) {
            const auto kid = String(jwk, "kid");
            if (kid.empty() || kid.size() > 128 || !Keys_.emplace(kid, ImportPublicJwk(jwk)).second) {
                throw std::runtime_error("Invalid KeyForge verification key ID");
            }
        }
    }

    ~ProfileVerifier() { OPENSSL_cleanse(ServiceToken_.data(), ServiceToken_.size()); }

    std::optional<Verification> Verify(std::string_view token, const std::string& shard, const std::string& scope) const {
        if (token.size() > 7000) return std::nullopt;
        try {
            const auto parts = SplitCompact(token, 3);
            const auto header = ParseBounded(DecodeBase64Url(parts[0]));
            if (!header.is_object() || String(header, "alg") != "PS512" || String(header, "typ") != "workload+jwt"
                || header.contains("crit")) return std::nullopt;
            const auto found = Keys_.find(String(header, "kid"));
            if (found == Keys_.end() || !VerifyPs512(found->second.get(),
                token.substr(0, parts[0].size() + 1 + parts[1].size()), DecodeBase64Url(parts[2]))) return std::nullopt;
            const auto claims = ParseBounded(DecodeBase64Url(parts[1]));
            const auto now = std::chrono::duration_cast<std::chrono::seconds>(
                std::chrono::system_clock::now().time_since_epoch()).count();
            if (!claims.is_object() || String(claims, "iss") != Issuer_ || String(claims, "token_use") != "workload"
                || String(claims, "application_id") != shard || !ContainsString(claims, "aud", shard)
                || !claims.at("Scopes").is_array()) return std::nullopt;
            for (const char* time : {"iat", "nbf", "exp"}) {
                const auto& field = claims.at(time);
                if (!field.is_number_integer() || (field.is_number_unsigned() && field.get<std::uint64_t>() > MaximumSafeInteger)) return std::nullopt;
                const auto timestamp = field.get<std::int64_t>();
                if (timestamp < 0 || timestamp > MaximumSafeInteger || (std::string_view(time) == "exp" ? timestamp <= now : timestamp > now)) {
                    return std::nullopt;
                }
            }
            Verification result{String(claims, "instance_id"), String(claims, "recipient_kid"), ContainsString(claims, "Scopes", scope)};
            if (!ValidInstance(result.Instance) || result.Kid.empty() || result.Kid.size() > 128) return std::nullopt;
            return result;
        } catch (...) {
            return std::nullopt;
        }
    }

    int CheckProfile(const std::string& token, const std::string& shard, const std::string& scope, const std::string& name) const {
        httplib::Client client(Endpoint_);
        if (!client.is_valid()) return 503;
        client.set_connection_timeout(1, 0);
        client.set_read_timeout(2, 0);
        client.set_write_timeout(1, 0);
        client.set_max_timeout(static_cast<time_t>(3500));
        client.set_follow_location(false);
        client.enable_server_certificate_verification(true);
        client.enable_server_hostname_verification(true);
        client.set_payload_max_length(AuthorityResponseLimit);
        std::string body;
        const Json input = {{"shard_id", shard}, {"capability", scope}, {"key", name}};
        const httplib::Headers headers{{"Authorization", "Bearer " + token}, {"X-Infra-Authority", ServiceToken_},
            {"Accept", "application/json"}};
        const auto result = client.Post("/api/v1/internal/workload/verify", headers, input.dump(), "application/json",
            [&](const char* data, std::size_t size) {
                if (size > AuthorityResponseLimit - body.size()) return false;
                body.append(data, size);
                return true;
            });
        if (!result) return 503;
        if (result->status == 401 || result->status == 403) return 403;
        if (result->status != 200) return 503;
        const auto decision = Json::parse(body, nullptr, false);
        if (decision.is_discarded()) return 503;
        if (!decision.is_object() || decision.value("allowed", Json(false)) != true
            || decision.value("token_allowed", Json(false)) != true
            || decision.value("profile_allowed", Json(false)) != true) return 403;
        return 200;
    }

private:
    std::string Endpoint_;
    std::string ServiceToken_;
    std::string Issuer_;
    std::map<std::string, Key> Keys_;
};

std::unique_ptr<httplib::Server> MakeListener() {
    const auto cert = Environment("KEYFORGE_TLS_CERT_FILE");
    const auto key = Environment("KEYFORGE_TLS_KEY_FILE");
    if (cert.empty() && key.empty()) {
        const auto host = Environment("KEYFORGE_HOST", "127.0.0.1");
        if (host != "127.0.0.1" && host != "::1" && host != "localhost")
            throw std::runtime_error("A non-loopback KeyForge listener requires TLS.");
        return std::make_unique<httplib::Server>();
    }
    if (cert.empty() || key.empty()) throw std::runtime_error("Incomplete KeyForge listener TLS configuration");
    return std::make_unique<httplib::SSLServer>(cert.c_str(), key.c_str());
}

} // namespace

struct WorkloadService::Implementation {
    Implementation(std::string path, std::string_view rootKey)
        : Registry(std::move(path), rootKey), AuthorityToken(ReadCredential("KEYFORGE_AUTHORITY_TOKEN_FILE")),
          AdminToken(ReadCredential("KEYFORGE_ADMIN_TOKEN_FILE")), Server(MakeListener()) {
        if (Equal(AuthorityToken, AdminToken)) throw std::runtime_error("Distinct KeyForge service credentials are required");
        const auto endpoint = Environment("KEYFORGE_WORKLOAD_AUTHORITY_URL");
        if (!endpoint.empty()) Verifier = std::make_unique<ProfileVerifier>(endpoint);
        Server->new_task_queue = [] { return new httplib::ThreadPool(8, 8, 64); };
        Server->set_read_timeout(4, 0).set_write_timeout(4, 0).set_keep_alive_max_count(1);
        Server->set_payload_max_length(MaximumRequestLength);
        Server->set_default_headers({{"Cache-Control", "no-store"}, {"X-Content-Type-Options", "nosniff"}});
        const auto handler = [this](const httplib::Request& request, httplib::Response& response) { Handle(request, response); };
        Server->Get("/.*", handler).Post("/.*", handler);
        Server->set_error_handler([](const httplib::Request& request, httplib::Response& response) {
            if (response.body.empty()) {
                const auto status = response.status == 404 && request.method != "POST" ? 405 : response.status;
                Error(response, status, status == 405 ? "method_not_allowed" : "bad_request");
            }
        });
    }

    ~Implementation() {
        Server->stop();
        if (Listener.joinable()) Listener.join();
        OPENSSL_cleanse(AuthorityToken.data(), AuthorityToken.size());
        OPENSSL_cleanse(AdminToken.data(), AdminToken.size());
    }

    void Start() {
        const auto host = Environment("KEYFORGE_HOST", "127.0.0.1");
        const auto configuredPort = Environment("KEYFORGE_PORT", "8070");
        int port = 0;
        const auto parsed = std::from_chars(configuredPort.data(), configuredPort.data() + configuredPort.size(), port);
        if (parsed.ec != std::errc{} || parsed.ptr != configuredPort.data() + configuredPort.size() || port < 1 || port > 65535
            || !Server->is_valid() || !Server->bind_to_port(host, port)) throw std::runtime_error("Could not bind KeyForge listener");
        Listener = std::thread([this] { Server->listen_after_bind(); });
    }

    void Handle(const httplib::Request& request, httplib::Response& response) {
        try {
            if (request.target != request.path) return Error(response, 404, "not_found");
            if (request.method == "GET" && request.path == "/health") {
                return Respond(response, 200, {{"status", "ok"}, {"service", "keyforge-workload"}});
            }
            if (request.method != "POST") return Error(response, 405, "method_not_allowed");
            if (request.get_header_value_count("Authorization") != 1) return Error(response, 401, "unauthorized");
            const auto authorization = request.get_header_value("Authorization");
            if (authorization.compare(0, 7, "Bearer ") != 0) return Error(response, 401, "unauthorized");
            const auto token = authorization.substr(7);
            const auto peer = NormalizeIp(request.remote_addr);
            if (peer.empty()) return Error(response, 403, "forbidden");

            Json input;
            try {
                input = ParseBounded(request.body);
            } catch (...) {
                return Error(response, 400, "bad_request");
            }
            if (!input.is_object()) return Error(response, 400, "bad_request");
            if (request.path == "/v1/kvs/read" || request.path == "/v1/kvs/write") {
                return KeyValue(response, input, token, peer, request.path == "/v1/kvs/write");
            }
            if (!IsToken(token)) return Error(response, 401, "unauthorized");
            const auto& path = request.path;
            if ((path.compare(0, 14, "/v1/authority/") == 0 && !Equal(token, AuthorityToken))
                || (path == "/v1/admin/enrollments" && !Equal(token, AdminToken))) return Error(response, 403, "forbidden");
            WorkloadIdentity identity{String(input, "shard_id"), String(input, "instance_id"), peer};
            if (!ValidShard(identity.Shard) || !ValidInstance(identity.Instance)) return Error(response, 400, "bad_request");
            if (path == "/v1/admin/enrollments") {
                const auto result = Registry.Enroll(identity);
                if (result.is_null()) return Error(response, 409, "invalid_or_existing_enrollment");
                return Respond(response, 201, result);
            }
            Json result;
            if (path == "/v1/register") {
                result = Registry.Register(identity, token);
            } else if (path == "/v1/authority/authorize") {
                identity.Peer = NormalizeIp(String(input, "peer_ip"));
                result = Registry.Authorize(identity);
            } else if (path == "/v1/authority/active") {
                return Respond(response, 200, {{"active", Registry.Active(identity, String(input, "key_id"))}});
            } else if (path == "/v1/heartbeat") {
                result = Registry.Heartbeat(identity, token);
            } else if (path == "/v1/terminate" && Registry.Terminate(identity, token)) {
                result = {{"terminated", true}};
            } else if (path == "/v1/decrypt") {
                const auto decrypted = Registry.Decrypt(identity, token, String(input, "ciphertext"));
                if (decrypted.empty()) return Error(response, 404, "decryption_denied");
                result = {{"token", decrypted}};
            } else if (path != "/v1/terminate") {
                return Error(response, 404, "not_found");
            }
            if (result.is_null()) return Error(response, 404, "registration_denied");
            Respond(response, 200, result);
        } catch (...) {
            Error(response, 503, "authority_unavailable");
        }
    }

    void KeyValue(httplib::Response& response, const Json& input, const std::string& token, const std::string& peer, bool write) {
        const auto shard = String(input, "shard_id");
        const auto name = String(input, "key");
        static const std::regex keyPattern(R"(^[A-Za-z0-9]+([._-][A-Za-z0-9]+)+$)");
        if (!ValidShard(shard) || name.size() > 128 || !std::regex_match(name, keyPattern)
            || input.size() != (write ? 3 : 2) || input.contains("value") != write) {
            return Error(response, 400, "bad_request");
        }
        if (!Verifier) return Error(response, 503, "key_value_unavailable");
        const Permit permit(VerificationsInFlight);
        if (!permit.Accepted) return Error(response, 503, "key_value_unavailable");
        const std::string scope = write ? "keyforge.kvs.write" : "keyforge.kvs.read";
        const auto claims = Verifier->Verify(token, shard, scope);
        if (!claims) return Error(response, 401, "unauthorized");
        const WorkloadIdentity identity{shard, claims->Instance, peer};
        if (!claims->HasScope || String(Registry.Authorize(identity), "key_id") != claims->Kid) return Error(response, 403, "forbidden");
        int status = Verifier->CheckProfile(token, shard, scope, name);
        if (status != 200) return Error(response, status, "key_value_request_rejected");
        const auto value = Registry.AccessValue(identity, claims->Kid, name, write ? &input.at("value") : nullptr, status);
        if (status != 200) return Error(response, status, "key_value_request_rejected");
        Respond(response, status, value);
    }

    WorkloadStore Registry;
    std::string AuthorityToken;
    std::string AdminToken;
    std::unique_ptr<ProfileVerifier> Verifier;
    std::unique_ptr<httplib::Server> Server;
    std::atomic<unsigned int> VerificationsInFlight{0};
    std::thread Listener;
};

std::shared_ptr<WorkloadService> WorkloadService::StartFromEnvironment() {
    auto path = Environment("KEYFORGE_STATE_PATH");
    if (path.empty()) return {};
    const auto encodedRoot = ReadCredential("KEYFORGE_ROOT_KEY_FILE");
    auto rootKey = DecodeBase64Url(encodedRoot);
    std::unique_ptr<Implementation> implementation;
    try {
        implementation = std::make_unique<Implementation>(std::move(path), rootKey);
    } catch (...) {
        OPENSSL_cleanse(rootKey.data(), rootKey.size());
        throw;
    }
    OPENSSL_cleanse(rootKey.data(), rootKey.size());
    implementation->Start();
    return std::shared_ptr<WorkloadService>(new WorkloadService(std::move(implementation)));
}

WorkloadService::WorkloadService(std::unique_ptr<Implementation> implementation) : Implementation_(std::move(implementation)) {}
WorkloadService::~WorkloadService() = default;
bool WorkloadService::IsRunning() const { return Implementation_->Server->is_running(); }

} // namespace KeyForge
