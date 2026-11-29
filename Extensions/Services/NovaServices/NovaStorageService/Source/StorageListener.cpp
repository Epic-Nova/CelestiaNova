#include "StorageListener.h"

#if defined(__linux__)
#include "StorageStore.h"
#include "ExtensionSpecific/PublicApiCatalog.h"
#include "httplib.h"

#include <algorithm>
#include <arpa/inet.h>
#include <cerrno>
#include <fcntl.h>
#include <map>
#include <openssl/crypto.h>
#include <regex>
#include <sys/stat.h>
#include <thread>
#include <unistd.h>

namespace NovaStorage {
namespace {

constexpr auto AuthorityPath = "/api/v1/internal/workload/verify";
constexpr auto HealthPath = "/health";
constexpr auto ReadPath = "/storage/v1/objects/read";
constexpr auto WritePath = "/storage/v1/objects";
constexpr auto GrantPath = "/storage/v1/spds/grants";
constexpr auto CatalogDefinitionPath = "/storage/v1/catalog/item-definition";
namespace Catalog = Core::PublicApiCatalog;

bool IsLoopback(std::string_view address) {
    in_addr value{};
    const std::string ipv4(address);
    return address == "::1" || (inet_pton(AF_INET, ipv4.c_str(), &value) == 1 &&
        (ntohl(value.s_addr) >> 24) == 127);
}

bool IsPrivateBind(const std::string& address) {
    in_addr value{};
    if (inet_pton(AF_INET, address.c_str(), &value) != 1) return false;
    const auto bytes = ntohl(value.s_addr);
    return bytes == 0 || (bytes & 0xff000000U) == 0x0a000000U ||
        (bytes & 0xfff00000U) == 0xac100000U || (bytes & 0xffff0000U) == 0xc0a80000U;
}

void ValidateListen(const ListenerOptions& options) {
    const bool privateBind = options.allowPrivateBind && IsPrivateBind(options.bindAddress);
    const bool tls = !options.certificate.empty() && !options.privateKey.empty();
    if (options.port < 1 || options.port > 65535 ||
        options.certificate.empty() != options.privateKey.empty() ||
        (!IsLoopback(options.bindAddress) && (!privateBind || (!tls && !options.allowInternalHttp)))) {
        throw std::runtime_error("Storage listen configuration is not private.");
    }
}

class ReadOnlyFile {
public:
    explicit ReadOnlyFile(const std::filesystem::path& path)
        : descriptor_(open(path.c_str(), O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK)) {}
    ~ReadOnlyFile() { if (descriptor_ >= 0) close(descriptor_); }
    ReadOnlyFile(const ReadOnlyFile&) = delete;
    ReadOnlyFile& operator=(const ReadOnlyFile&) = delete;
    int Get() const { return descriptor_; }

private:
    int descriptor_;
};

std::string ReadPrivateFile(const std::filesystem::path& path, std::size_t limit) {
    if (!path.is_absolute()) throw std::runtime_error("Storage configuration path is invalid.");
    const ReadOnlyFile file(path);
    struct stat info {};
    if (file.Get() < 0 || fstat(file.Get(), &info) != 0 || !S_ISREG(info.st_mode) ||
        (info.st_uid != geteuid() && info.st_uid != 0) || (info.st_mode & 0077) != 0 ||
        info.st_size < 1 || static_cast<std::uintmax_t>(info.st_size) > limit) {
        throw std::runtime_error("Storage configuration file is unavailable.");
    }
    std::string token(static_cast<std::size_t>(info.st_size), '\0');
    std::size_t consumed = 0;
    while (consumed < token.size()) {
        const auto amount = read(file.Get(), token.data() + consumed, token.size() - consumed);
        if (amount < 0 && errno == EINTR) continue;
        if (amount <= 0) throw std::runtime_error("Storage configuration file could not be read.");
        consumed += static_cast<std::size_t>(amount);
    }
    char trailing = '\0';
    if (read(file.Get(), &trailing, 1) != 0) throw std::runtime_error("Storage configuration file changed.");
    return token;
}

std::string ReadAuthorityCredential(const std::filesystem::path& path) {
    auto token = ReadPrivateFile(path, 44);
    if (token.back() == '\n') token.pop_back();
    if (token.size() != 43 || !IsBase64Url(token)) throw std::runtime_error("Storage authority credential is invalid.");
    return token;
}

std::string TrustedOrigin(const std::string& origin, bool allowInternalHttp, std::string_view privateOrigin) {
    static const std::regex https(R"(^https://(?:[A-Za-z0-9][A-Za-z0-9.-]*|\[[0-9A-Fa-f:]+\])(?::[0-9]{1,5})?$)");
    if (origin.size() <= 512 && (std::regex_match(origin, https) || (allowInternalHttp && origin == privateOrigin))) {
        return origin;
    }
    throw std::runtime_error("Storage trusted origin must use HTTPS or the exact private Compose endpoint.");
}

bool IsJsonMediaType(std::string_view type) {
    constexpr std::string_view canonical = "application/json";
    if (type == canonical) return true;
    if (type.substr(0, canonical.size()) == canonical && type.size() > canonical.size() &&
        type[canonical.size()] == ';') {
        auto charset = type.substr(canonical.size() + 1);
        while (!charset.empty() && charset.front() == ' ') charset.remove_prefix(1);
        return charset == "charset=utf-8" || charset == "charset=UTF-8";
    }
    return false;
}

std::string Bearer(const httplib::Request& request) {
    if (request.get_header_value_count("Authorization") != 1) throw Fault(401, "unauthorized");
    const auto authorization = request.get_header_value("Authorization");
    constexpr std::string_view prefix = "Bearer ";
    if (authorization.compare(0, prefix.size(), prefix) != 0 ||
        !IsBearer(std::string_view(authorization).substr(prefix.size()))) {
        throw Fault(401, "unauthorized");
    }
    return authorization;
}

void PreparePeer(httplib::Client& client, std::size_t maximumBytes) {
    client.enable_server_certificate_verification(true);
    client.enable_server_hostname_verification(true);
    client.set_connection_timeout(1);
    client.set_read_timeout(2);
    client.set_write_timeout(1);
    client.set_max_timeout(std::chrono::seconds(3));
    client.set_follow_location(false);
    client.set_payload_max_length(maximumBytes);
}

class Authority {
public:
    explicit Authority(const ListenerOptions& options)
        : origin_(TrustedOrigin(options.authorityOrigin, options.allowInternalHttp, "http://auth-api:8080")),
          credential_(ReadAuthorityCredential(options.authorityCredential)) {}

    void Check(const Target& target, const char* capability, const std::string& authorization) const {
        httplib::Client client(origin_);
        PreparePeer(client, 2048);
        const httplib::Headers headers{{"Authorization", authorization}, {"X-Infra-Authority", credential_},
            {"Accept", "application/json"}};
        const auto payload = Json{{"shard_id", target.shard}, {"capability", capability},
            {"application_id", target.application}, {"account_id", target.account}}.dump();
        const auto response = client.Post(AuthorityPath, headers, payload, "application/json");
        if (!response) throw Fault(503, "verification_unavailable");
        if (response->status == 401) throw Fault(401, "unauthorized");
        if (response->status == 403) throw Fault(403, "forbidden");
        if (response->status != 200 || !IsJsonMediaType(response->get_header_value("Content-Type"))) {
            throw Fault(503, "verification_unavailable");
        }
        Json decision;
        try {
            decision = ParseJson(response->body, 2048);
        } catch (const Fault&) {
            throw Fault(503, "verification_unavailable");
        }
        if (!decision.is_object() || decision.size() != 3 || !decision.contains("allowed") ||
            !decision.contains("token_allowed") || !decision.contains("profile_allowed") ||
            !decision["allowed"].is_boolean() || !decision["token_allowed"].is_boolean() ||
            !decision["profile_allowed"].is_boolean()) {
            throw Fault(503, "verification_unavailable");
        }
        if (!decision["allowed"].get<bool>() || !decision["token_allowed"].get<bool>() ||
            !decision["profile_allowed"].get<bool>()) {
            throw Fault(403, "forbidden");
        }
    }

private:
    const std::string origin_;
    const std::string credential_;
};

bool PublicDefinitionPath(std::string_view reference, const std::string& application) {
    constexpr std::string_view publicPrefix = "cdn:Public/";
    const auto scopedPrefix = "cdn:Public:Application/" + application + "/";
    if (reference.substr(0, publicPrefix.size()) == publicPrefix) {
        reference.remove_prefix(publicPrefix.size());
    } else if (reference.substr(0, scopedPrefix.size()) == scopedPrefix) {
        reference.remove_prefix(scopedPrefix.size());
    } else {
        return false;
    }
    if (reference.empty() || reference.size() > 240) return false;
    for (;;) {
        const auto slash = reference.find('/');
        const auto part = reference.substr(0, slash);
        if (part.empty() || part.front() == '.' || !std::all_of(part.begin(), part.end(), [](char character) {
            return Catalog::IsLetterOrDigit(character) || character == '-' || character == '_' || character == '.';
        })) return false;
        if (slash == std::string_view::npos) return true;
        reference.remove_prefix(slash + 1);
    }
}

bool IsDigest(std::string_view digest) {
    return digest.size() == 64 && digest.find_first_not_of("0123456789abcdef") == std::string_view::npos;
}

bool IsDefinitionVersion(std::string_view version) {
    static const std::regex pattern(
        R"(^[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*)?(?:\+[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*)?$)");
    return version.size() <= 64 && std::regex_match(version.begin(), version.end(), pattern);
}

class Definitions {
public:
    explicit Definitions(const ListenerOptions& options)
        : environment_(options.cdnEnvironment.empty() ? std::string(Catalog::DefaultEnvironment) : options.cdnEnvironment),
          deployment_(options.cdnDeployment.empty() ? std::string(Catalog::DefaultDeployment) : options.cdnDeployment) {
        if (!Catalog::IsEnvironment(environment_) || !Catalog::IsDeployment(deployment_)) {
            throw std::runtime_error("Storage CDN layer is invalid.");
        }
        if (options.itemDefinitions.empty() && options.cdnOrigin.empty()) return;
        origin_ = TrustedOrigin(options.cdnOrigin, options.allowInternalHttp, "http://cdn:8091");
        constexpr std::size_t manifestLimit = 256 * 1024;
        const auto manifest = ParseJson(ReadPrivateFile(options.itemDefinitions, manifestLimit), manifestLimit);
        if (!manifest.is_object() || manifest.size() != 2 || !manifest.at("schema_version").is_number_integer() ||
            manifest.at("schema_version") != ApplicationSchemaVersion ||
            !manifest.at("definitions").is_array() || manifest.at("definitions").empty() ||
            manifest.at("definitions").size() > 1024) {
            throw std::runtime_error("Storage item definition manifest is invalid.");
        }
        for (const auto& record : manifest.at("definitions")) {
            if (!record.is_object() || record.size() != 5) throw std::runtime_error("Invalid Storage definition entry.");
            const auto application = record.at("application_id").get<std::string>();
            const auto item = record.at("item_id").get<std::string>();
            DefinitionStamp stamp{record.at("reference").get<std::string>(), record.at("version").get<std::string>(),
                record.at("sha256").get<std::string>()};
            if (!IsApplicationId(application) || !IsItemId(item) || !PublicDefinitionPath(stamp.reference, application) ||
                !IsDefinitionVersion(stamp.version) || !IsDigest(stamp.sha256) ||
                !entries_.emplace(std::make_pair(application, item), std::move(stamp)).second) {
                throw std::runtime_error("Invalid or duplicate Storage definition entry.");
            }
        }
    }

    std::optional<DefinitionStamp> Pin(const GrantRequest& grant) const {
        if (origin_.empty()) return std::nullopt;
        return Confirm(grant.target.application, grant.item, 403);
    }

    DefinitionStamp Confirm(const std::string& application, const std::string& item, int missingStatus) const {
        const auto entry = entries_.find({application, item});
        if (entry == entries_.end()) throw Fault(missingStatus, missingStatus == 403 ? "definition_not_allowed" : "definition_not_found");
        const auto& stamp = entry->second;
        const auto request = Json{{"reference", stamp.reference}, {"version", stamp.version},
            {"environment", environment_}, {"deployment", deployment_}};
        httplib::Client client(origin_);
        PreparePeer(client, 4096);
        const auto response = client.Post("/v1/cdn/resolve", httplib::Headers{{"Accept", "application/json"}},
            request.dump(), "application/json");
        if (!response || response->status != 200 || !IsJsonMediaType(response->get_header_value("Content-Type"))) {
            throw Fault(503, "definition_unavailable");
        }
        try {
            const auto resolved = ParseJson(response->body, 4096);
            if (!resolved.is_object() || !resolved.at("schema_version").is_number_integer() ||
                resolved.at("schema_version") != ApplicationSchemaVersion ||
                resolved.at("reference") != stamp.reference || resolved.at("version") != stamp.version ||
                resolved.at("environment") != environment_ || resolved.at("deployment") != deployment_ ||
                resolved.at("visibility") != "public" ||
                resolved.at("sha256") != stamp.sha256 || resolved.at("content_type") != "application/json" ||
                !resolved.at("size").is_number_integer() || resolved.at("size") < 1 ||
                resolved.at("size") > MaximumInteger) {
                throw Fault(503, "definition_unavailable");
            }
        } catch (...) {
            throw Fault(503, "definition_unavailable");
        }
        return stamp;
    }

private:
    std::string origin_;
    const std::string environment_;
    const std::string deployment_;
    std::map<std::pair<std::string, std::string>, DefinitionStamp> entries_;
};

void Send(httplib::Response& response, int status, Json body) {
    response.status = status;
    response.set_content(body.dump(), "application/json");
}

void SendFault(httplib::Response& response, int status, const char* code) {
    Send(response, status, {{"schema_version", ApplicationSchemaVersion}, {"error", {{"code", code}}}});
}

using Handled = httplib::Server::HandlerResponse;

Handled InspectRequest(const httplib::Request& request, httplib::Response& response) {
    const auto& path = request.path;
    const char* method = path == ReadPath || path == GrantPath || path == CatalogDefinitionPath ? "POST" : path == WritePath ? "PUT" : "GET";
    if (request.target != path || (path != ReadPath && path != WritePath && path != GrantPath && path != HealthPath && path != CatalogDefinitionPath)) {
        SendFault(response, 404, "not_found");
    } else if (request.method != method && !(path == HealthPath && request.method == "HEAD")) {
        response.set_header("Allow", path == HealthPath ? "GET, HEAD" : method);
        SendFault(response, 405, "method_not_allowed");
    } else if (path != HealthPath &&
        (request.get_header_value_count("Content-Type") != 1 || !IsJsonMediaType(request.get_header_value("Content-Type")))) {
        SendFault(response, 415, "unsupported_media_type");
    } else {
        return Handled::Unhandled;
    }
    return Handled::Handled;
}

Json ObjectData(const ObjectRequest& request, const ObjectRecord& record) {
    return Envelope({{"application_id", request.target.application}, {"account_id", request.target.account},
        {"object_key", request.key}, {"revision", record.revision}, {"value", record.value}});
}

Json ReceiptData(const GrantRequest& operation, const GrantReceipt& receipt) {
    Json result{{"application_id", operation.target.application}, {"account_id", operation.target.account},
        {"grant_id", operation.grant}, {"item_id", operation.item}, {"quantity", operation.quantity},
        {"balance", receipt.balance}, {"revision", receipt.revision}};
    if (receipt.definition) {
        result["definition"] = {{"reference", receipt.definition->reference}, {"version", receipt.definition->version},
            {"sha256", receipt.definition->sha256}};
    }
    return Envelope(std::move(result));
}

template <class Operation>
void Execute(const httplib::Request& request, httplib::Response& response, Operation operation) {
    try {
        const auto token = Bearer(request);
        const auto input = ParseJson(request.body);
        Send(response, 200, operation(input, token));
    } catch (const Fault& error) {
        SendFault(response, error.status, error.what());
    } catch (...) {
        SendFault(response, 503, "storage_unavailable");
    }
}

} // namespace

struct Listener::Runtime {
    Authority authority;
    Definitions definitions;
    Store store;
    const std::string catalogCredential;
    std::unique_ptr<httplib::Server> http;
    std::thread worker;

    explicit Runtime(const ListenerOptions& options)
        : authority(options), definitions(options), store(options.stateDirectory),
          catalogCredential(options.catalogCredential.empty() ? std::string{} : ReadAuthorityCredential(options.catalogCredential)) {
        if (!catalogCredential.empty() && catalogCredential == ReadAuthorityCredential(options.authorityCredential)) {
            throw std::runtime_error("Storage catalog credential must be distinct from the workload verifier credential.");
        }
        if (options.certificate.empty()) {
            http = std::make_unique<httplib::Server>();
        } else {
            http = std::make_unique<httplib::SSLServer>(options.certificate.c_str(), options.privateKey.c_str());
        }
        http->new_task_queue = [] { return new httplib::ThreadPool(8, 16, 32); };
        http->set_read_timeout(3);
        http->set_write_timeout(3);
        http->set_keep_alive_max_count(20);
        http->set_keep_alive_timeout(2);
        http->set_payload_max_length(MaximumRequestBytes);
        http->set_default_headers({{"Cache-Control", "no-store"}, {"X-Content-Type-Options", "nosniff"}});
        http->set_pre_routing_handler(InspectRequest);
        http->set_error_handler([](const auto&, auto& response) {
            if (!response.body.empty()) return;
            const char* code = response.status == 413 ? "request_too_large" : "invalid_request";
            SendFault(response, response.status, code);
        });
        http->Get(HealthPath, [](const auto&, auto& response) {
            Send(response, 200, Envelope({{"status", "ready"}, {"service", "nova-storage"}}));
        });
        http->Post(CatalogDefinitionPath, [this](const httplib::Request& request, httplib::Response& response) {
            try {
                const auto supplied = request.get_header_value("X-Storage-Catalog-Read");
                if (catalogCredential.empty()) throw Fault(404, "not_found");
                if (request.get_header_value_count("X-Storage-Catalog-Read") != 1 || supplied.size() != catalogCredential.size() ||
                    CRYPTO_memcmp(supplied.data(), catalogCredential.data(), supplied.size()) != 0) throw Fault(401, "unauthorized");
                const auto input = ParseJson(request.body, 512);
                if (!input.is_object() || input.size() != 2 || !input.contains("application_id") || !input.at("application_id").is_string() ||
                    !input.contains("item_id") || !input.at("item_id").is_string()) throw Fault(400, "invalid_request");
                const auto application = input.at("application_id").get<std::string>();
                const auto item = input.at("item_id").get<std::string>();
                if (!IsApplicationId(application) || !IsItemId(item)) throw Fault(400, "invalid_request");
                const auto stamp = definitions.Confirm(application, item, 404);
                Send(response, 200, Envelope({{"application_id", application}, {"item_id", item},
                    {"reference", stamp.reference}, {"version", stamp.version}, {"sha256", stamp.sha256}}));
            } catch (const Fault& error) {
                SendFault(response, error.status, error.what());
            } catch (...) {
                SendFault(response, 503, "storage_unavailable");
            }
        });
        http->Post(ReadPath, [this](const auto& request, auto& response) {
            Execute(request, response, [this](const auto& input, const auto& bearer) {
                const auto object = ParseRead(input);
                authority.Check(object.target, "storage.objects.read", bearer);
                const auto record = store.Read(object);
                if (!record) throw Fault(404, "object_not_found");
                return ObjectData(object, *record);
            });
        });
        http->Put(WritePath, [this](const auto& request, auto& response) {
            Execute(request, response, [this](const auto& input, const auto& bearer) {
                const auto object = ParseWrite(input);
                authority.Check(object.object.target, "storage.objects.write", bearer);
                return ObjectData(object.object, store.Write(object));
            });
        });
        http->Post(GrantPath, [this](const auto& request, auto& response) {
            Execute(request, response, [this](const auto& input, const auto& bearer) {
                const auto operation = ParseGrant(input);
                authority.Check(operation.target, "storage.spds.grant", bearer);
                if (const auto prior = store.ReplayGrant(operation)) return ReceiptData(operation, *prior);
                return ReceiptData(operation, store.Grant(operation, definitions.Pin(operation)));
            });
        });
        if (!http->is_valid() || !http->bind_to_port(options.bindAddress, options.port)) {
            throw std::runtime_error("Storage listener could not bind.");
        }
        worker = std::thread([this] { http->listen_after_bind(); });
        http->wait_until_ready();
    }

    ~Runtime() {
        http->stop();
        if (worker.joinable()) worker.join();
    }
};

Listener::Listener(const ListenerOptions& options) {
    ValidateListen(options);
    runtime_ = std::make_unique<Runtime>(options);
}
Listener::~Listener() = default;
bool Listener::Ready() const { return runtime_->http->is_running(); }

} // namespace NovaStorage
#endif
