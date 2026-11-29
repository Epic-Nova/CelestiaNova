#include "CdnRuntime.h"

#include "CdnIndex.h"
#include "CdnMetadata.h"
#include "ExtensionSpecific/PublicApiCatalog.h"
#include "RegistryArtifacts.h"
#include "httplib.h"
#include <openssl/crypto.h>

#include <algorithm>
#include <atomic>
#include <charconv>
#include <chrono>
#include <cstdlib>
#include <optional>
#include <regex>
#include <set>
#include <stdexcept>
#include <thread>

namespace NovaCDN {
namespace {

using Json = nlohmann::json;
using HandlerResponse = httplib::Server::HandlerResponse;
namespace Catalog = Core::PublicApiCatalog;
constexpr auto ResolvePath = "/v1/cdn/resolve";
constexpr auto ListPath = "/v1/cdn/assets";
constexpr auto BrowsePath = "/v1/cdn/browse";
constexpr auto AssetPrefix = "/v1/cdn/assets/";
constexpr auto StatusPath = "/v1/cdn/status";
constexpr std::string_view VerifyPath = "/api/v1/internal/cdn/verify";
constexpr auto VerifyBatchPath = "/api/v1/internal/cdn/verify-batch";
constexpr std::size_t BrowseBatchSize = 32;
constexpr auto BrowseDeadline = std::chrono::seconds(2);
constexpr std::uint64_t MaximumActiveAssetBytes = 256ULL * 1024 * 1024;

struct CdnFault : std::runtime_error {
    CdnFault(int statusCode, const char* message) : std::runtime_error(message), status(statusCode) {}
    int status;
};

std::string Environment(const char* name, const char* fallback = "") {
    const auto* value = std::getenv(name);
    return value && *value ? value : fallback;
}

std::filesystem::path ArtifactRoot() {
#ifdef _WIN32
    const auto* value = _wgetenv(L"CELESTIA_CDN_ARTIFACT_ROOT");
    return value ? std::filesystem::path(value) : std::filesystem::path();
#else
    return Environment("CELESTIA_CDN_ARTIFACT_ROOT");
#endif
}

int ListenPort() {
    const auto value = Environment("CELESTIA_CDN_PORT", "8091");
    int result = 0;
    const auto parsed = std::from_chars(value.data(), value.data() + value.size(), result);
    if (parsed.ec != std::errc{} || parsed.ptr != value.data() + value.size() || result < 1 || result > 65535) {
        throw std::runtime_error("Invalid CDN listen port.");
    }
    return result;
}

struct Authority {
    std::string origin;
    std::string credential;
};

std::optional<Authority> LoadAuthority() {
    const auto url = Environment("CELESTIA_CDN_AUTHORITY_URL");
    const auto credentialPath = Environment("CELESTIA_CDN_AUTHORITY_TOKEN_FILE");
    if (url.empty() || credentialPath.empty() || url.size() <= VerifyPath.size() ||
        std::string_view(url).substr(url.size() - VerifyPath.size()) != VerifyPath) return std::nullopt;
    auto origin = url.substr(0, url.size() - VerifyPath.size());
    static const std::regex tls(R"(^https://(?:[A-Za-z0-9][A-Za-z0-9.-]*|\[[0-9A-Fa-f:]+\])(?::[0-9]{1,5})?$)");
    const bool local = origin == "http://auth-api:8080" && Environment("CELESTIA_CDN_ALLOW_INTERNAL_HTTP") == "true";
    if (!local && !std::regex_match(origin, tls)) return std::nullopt;
    try {
        return Authority{std::move(origin), ReadAuthorityToken(std::filesystem::u8path(credentialPath))};
    } catch (const std::runtime_error&) {
        return std::nullopt;
    }
}

bool EqualsIgnoreCase(std::string_view value, std::string_view expected) {
    return value.size() == expected.size() && std::equal(value.begin(), value.end(), expected.begin(),
        [](char left, char right) {
            return (left >= 'A' && left <= 'Z' ? left - 'A' + 'a' : left) == right;
        });
}

std::string Bearer(const httplib::Request& request) {
    const auto header = request.get_header_value("Authorization");
    if (request.get_header_value_count("Authorization") != 1 || header.size() < 8 || header.size() > 7800 ||
        !EqualsIgnoreCase(std::string_view(header).substr(0, 7), "bearer ")) throw CdnFault(401, "cdn.unauthenticated");
    auto remaining = std::string_view(header).substr(7);
    const auto isSegment = [](std::string_view value) {
        return !value.empty() && std::all_of(value.begin(), value.end(), [](char c) {
            return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || c == '_' || c == '-';
        });
    };
    for (int part = 0; part < 2; ++part) {
        const auto dot = remaining.find('.');
        if (dot == std::string_view::npos || !isSegment(remaining.substr(0, dot))) throw CdnFault(401, "cdn.unauthenticated");
        remaining.remove_prefix(dot + 1);
    }
    if (!isSegment(remaining)) throw CdnFault(401, "cdn.unauthenticated");
    return header.substr(7);
}

void ConfigureAuthorityClient(httplib::Client& client) {
    if (!client.is_valid()) throw CdnFault(503, "cdn.authority_unavailable");
    client.enable_server_certificate_verification(true);
    client.enable_server_hostname_verification(true);
    client.set_follow_location(false);
    client.set_connection_timeout(1);
    client.set_read_timeout(2);
    client.set_write_timeout(1);
    client.set_max_timeout(std::chrono::seconds(2));
    client.set_payload_max_length(2048);
}

Json AssetPolicy(const PublishedAsset& asset) {
    const auto& selection = asset.selection;
    return {{"reference", selection.reference}, {"version", selection.version}, {"environment", selection.environment},
        {"deployment", selection.deployment}, {"sha256", asset.sha256}};
}

httplib::Headers AuthorityHeaders(std::string_view jwt, const Authority& authority) {
    return {{"Authorization", "Bearer " + std::string(jwt)}, {"X-Infra-Authority", authority.credential},
        {"Accept", "application/json"}};
}

void Authorize(std::string_view jwt, const PublishedAsset& asset, const std::optional<Authority>& authority) {
    if (asset.selection.visibility == Visibility::Public) return;
    if (!authority) throw CdnFault(503, "cdn.authority_unavailable");

    httplib::Client client(authority->origin);
    ConfigureAuthorityClient(client);
    auto body = AssetPolicy(asset);
    body["capability"] = "cdn.content.read";
    const auto reply = client.Post(std::string(VerifyPath), AuthorityHeaders(jwt, *authority), body.dump(), "application/json");
    if (!reply) throw CdnFault(503, "cdn.authority_unavailable");
    if (reply->status == 401 || reply->status == 403) throw CdnFault(403, "cdn.forbidden");
    if (reply->status != 200) throw CdnFault(503, "cdn.authority_unavailable");
    const auto result = Json::parse(reply->body, nullptr, false);
    if (!result.is_object() || !result.contains("allowed") || !result.at("allowed").is_boolean() ||
        !result.contains("token_allowed") || !result.at("token_allowed").is_boolean() ||
        !result.contains("resource_allowed") || !result.at("resource_allowed").is_boolean()) {
        throw CdnFault(503, "cdn.authority_unavailable");
    }
    if (result.at("allowed") != true || result.at("token_allowed") != true || result.at("resource_allowed") != true) {
        throw CdnFault(403, "cdn.forbidden");
    }
}

Json AuthorizeBatch(httplib::Client& client, const httplib::Headers& headers, const Json& assets,
                    std::chrono::steady_clock::time_point deadline) {
    const auto remaining = std::chrono::duration_cast<std::chrono::milliseconds>(deadline - std::chrono::steady_clock::now());
    if (remaining.count() <= 0) throw CdnFault(503, "cdn.authority_unavailable");
    client.set_max_timeout(remaining);
    const auto body = Json{{"capability", "cdn.content.read"}, {"assets", assets}}.dump();
    if (body.size() > 32768) throw CdnFault(503, "cdn.authority_unavailable");
    const auto reply = client.Post(VerifyBatchPath, headers, body, "application/json");
    if (reply && reply->status == 401) throw CdnFault(401, "cdn.unauthenticated");
    if (!reply || reply->status != 200) throw CdnFault(503, "cdn.authority_unavailable");
    auto decision = Json::parse(reply->body, nullptr, false);
    if (!decision.is_object() || !decision.contains("allowed") || !decision.at("allowed").is_array() ||
        decision.at("allowed").size() != assets.size() || !std::all_of(decision.at("allowed").begin(),
            decision.at("allowed").end(), [](const auto& item) { return item.is_boolean(); })) {
        throw CdnFault(503, "cdn.authority_unavailable");
    }
    return std::move(decision.at("allowed"));
}

class AssetLease {
public:
    AssetLease(std::atomic<std::uint64_t>& active, std::uint64_t bytes) : active_(active), bytes_(bytes) {
        auto count = active_.load();
        while (true) {
            if (count > MaximumActiveAssetBytes - bytes_) throw CdnFault(503, "cdn.busy");
            if (active_.compare_exchange_weak(count, count + bytes_)) break;
        }
    }
    ~AssetLease() { active_.fetch_sub(bytes_); }
    AssetLease(const AssetLease&) = delete;
    AssetLease& operator=(const AssetLease&) = delete;

private:
    std::atomic<std::uint64_t>& active_;
    const std::uint64_t bytes_;
};

struct AssetSnapshot {
    AssetSnapshot(std::atomic<std::uint64_t>& active, const std::filesystem::path& root, const PublishedAsset& asset)
        : lease(active, asset.bytes), bytes(ReadPublishedAsset(root, asset.sha256, asset.bytes)) {}
    AssetLease lease;
    const std::string bytes;
};

void SetCachePolicy(httplib::Response& response, const char* value) {
    const auto previous = response.headers.equal_range("Cache-Control");
    response.headers.erase(previous.first, previous.second);
    response.set_header("Cache-Control", value);
}

void SendFault(httplib::Response& response, const CdnFault& fault) {
    SetCachePolicy(response, "no-store");
    response.headers.erase("ETag");
    response.headers.erase("Content-Disposition");
    response.status = fault.status;
    if (fault.status == 401) response.set_header("WWW-Authenticate", "Bearer");
    response.set_content(Json{{"error", {{"code", fault.what()}}}}.dump(), "application/json");
}

HandlerResponse CheckRequest(const httplib::Request& request, httplib::Response& response) {
    std::size_t bytes = 0;
    for (const auto& [name, value] : request.headers) bytes += name.size() + value.size() + 4;
    if (request.headers.size() > 64 || bytes > 8192) {
        SendFault(response, CdnFault(431, "cdn.invalid_request"));
        return HandlerResponse::Handled;
    }
    const bool list = request.path == ListPath || request.path == BrowsePath;
    const bool resolve = request.path == ResolvePath;
    const bool asset = request.path.rfind(AssetPrefix, 0) == 0 &&
        IsSha256(std::string_view(request.path).substr(std::string_view(AssetPrefix).size()));
    const bool registry = request.path == "/v1/cdn/registry/ready" ||
        request.path.rfind("/v1/cdn/registry/objects/", 0) == 0;
    const auto queryStart = request.target.find('?');
    if (std::string_view(request.target).substr(0, queryStart) != request.path ||
        (!list && !asset && queryStart != std::string::npos)) {
        SendFault(response, CdnFault(404, "cdn.not_found"));
        return HandlerResponse::Handled;
    }
    const bool read = asset || list || registry || request.path == StatusPath;
    if (!resolve && !read) {
        SendFault(response, CdnFault(404, "cdn.not_found"));
        return HandlerResponse::Handled;
    }
    if ((list && request.has_header("Range")) || (asset && (request.get_header_value_count("Range") > 1 ||
        request.get_header_value("Range").find(',') != std::string::npos))) {
        SendFault(response, CdnFault(416, "cdn.range_not_supported"));
        return HandlerResponse::Handled;
    }
    if ((resolve && request.method == "POST") || (read && (request.method == "GET" || request.method == "HEAD"))) {
        return HandlerResponse::Unhandled;
    }
    response.set_header("Allow", resolve ? "POST" : "GET, HEAD");
    SendFault(response, CdnFault(405, "cdn.method_not_allowed"));
    return HandlerResponse::Handled;
}

[[noreturn]] void InvalidListQuery() { throw CdnFault(400, "cdn.invalid_request"); }

std::size_t ReadPageNumber(const std::string& value, std::size_t maximum) {
    if (value.empty() || value.size() > 4 || value.front() < '1' || value.front() > '9') InvalidListQuery();
    std::size_t parsed = 0;
    const auto end = value.data() + value.size();
    const auto result = std::from_chars(value.data(), end, parsed);
    if (result.ec != std::errc{} || result.ptr != end || parsed > maximum) InvalidListQuery();
    return parsed;
}

bool CheckQueryShape(const httplib::Request& request, std::size_t maximumBytes, std::size_t maximumFields) {
    const auto separator = request.target.find('?');
    if (separator == std::string::npos) {
        if (!request.params.empty()) InvalidListQuery();
        return false;
    }
    const auto raw = std::string_view(request.target).substr(separator + 1);
    if (raw.empty() || raw.size() > maximumBytes || request.params.size() > maximumFields ||
        1 + static_cast<std::size_t>(std::count(raw.begin(), raw.end(), '&')) != request.params.size()) InvalidListQuery();
    for (const auto& [name, value] : request.params) {
        if (request.params.count(name) != 1) InvalidListQuery();
    }
    return true;
}

PublicAssetQuery ReadListQuery(const httplib::Request& request) {
    PublicAssetQuery query{std::string(Catalog::DefaultEnvironment), std::string(Catalog::DefaultDeployment), "", 1, 20};
    if (!CheckQueryShape(request, 640, 5)) return query;
    for (const auto& [name, value] : request.params) {
        if (name == "page") {
            query.page = ReadPageNumber(value, 1000);
        } else if (name == "per_page") {
            query.perPage = ReadPageNumber(value, 50);
        } else if (name == "environment" && Catalog::IsEnvironment(value)) {
            query.environment = value;
        } else if (name == "deployment" && Catalog::IsDeployment(value)) {
            query.deployment = value;
        } else if (name == "query" && !value.empty() && value.size() <= 160 &&
            std::all_of(value.begin(), value.end(), [](char character) {
                return Catalog::IsLetterOrDigit(character) || std::string_view(":/._-+").find(character) != std::string_view::npos;
            })) {
            query.query = value;
        } else {
            InvalidListQuery();
        }
    }
    return query;
}

bool IsBrowsePrefix(std::string_view prefix) {
    if (prefix == "cdn:") return true;
    if (prefix.size() < 6 || prefix.size() > 512 || prefix.substr(0, 4) != "cdn:" || prefix.back() != '/' ||
        prefix.find("/.") != std::string_view::npos || prefix.find("//") != std::string_view::npos || prefix[4] == '.' || prefix[4] == '/') {
        return false;
    }
    return std::all_of(prefix.begin(), prefix.end(), [](char character) {
        return Catalog::IsLetterOrDigit(character) || std::string_view(":/._-").find(character) != std::string_view::npos;
    });
}

BrowseQuery ReadBrowseQuery(const httplib::Request& request) {
    BrowseQuery query{std::string(Catalog::DefaultEnvironment), std::string(Catalog::DefaultDeployment), "cdn:"};
    if (!CheckQueryShape(request, 1740, 5)) return query;
    for (const auto& [name, value] : request.params) {
        if (name == "page") query.page = ReadPageNumber(value, 1000);
        else if (name == "per_page") query.perPage = ReadPageNumber(value, BrowseBatchSize);
        else if (name == "environment" && Catalog::IsEnvironment(value)) query.environment = value;
        else if (name == "deployment" && Catalog::IsDeployment(value)) query.deployment = value;
        else if (name == "prefix" && IsBrowsePrefix(value)) query.prefix = value;
        else InvalidListQuery();
    }
    return query;
}

void CheckAssetBranch(const httplib::Request& request, const Selection& selected) {
    if (!CheckQueryShape(request, 96, 2)) return;
    if (request.params.size() != 2 || request.params.count("environment") != 1 || request.params.count("deployment") != 1) {
        InvalidListQuery();
    }
    const auto environment = request.get_param_value("environment");
    const auto deployment = request.get_param_value("deployment");
    if (!Catalog::IsEnvironment(environment) || !Catalog::IsDeployment(deployment)) InvalidListQuery();
    if (environment != selected.environment || deployment != selected.deployment) throw CdnFault(404, "cdn.not_found");
}

struct BrowseEntry {
    const PublishedAsset* asset;
    std::string_view name;
    std::string_view folder;
};

Json Browse(const BrowseQuery& query, const CdnMetadata& metadata, std::string_view jwt,
            const std::optional<Authority>& authority) {
    const auto deadline = std::chrono::steady_clock::now() + BrowseDeadline;
    const auto candidates = metadata.Candidates(query, jwt.empty());
    const auto skip = (query.page - 1) * query.perPage;
    std::size_t visible = 0;
    std::set<std::string_view> folders;
    auto entries = Json::array();
    auto batch = std::vector<BrowseEntry>();
    batch.reserve(BrowseBatchSize);
    std::unique_ptr<httplib::Client> client;
    httplib::Headers headers;
    auto next = candidates.begin();
    while (next != candidates.end() && visible <= skip + query.perPage) {
        batch.clear();
        auto restricted = Json::array();
        while (next != candidates.end() && batch.size() < BrowseBatchSize) {
            const auto* asset = *next++;
            const std::string_view reference = asset->selection.reference;
            const auto suffix = reference.substr(query.prefix.size());
            const auto slash = suffix.find('/');
            const auto folder = slash == std::string_view::npos ? std::string_view{} : reference.substr(0, query.prefix.size() + slash + 1);
            if (suffix.empty() || (!folder.empty() && folders.count(folder) != 0)) continue;
            batch.push_back({asset, suffix.substr(0, slash), folder});
            if (asset->selection.visibility != Visibility::Public) restricted.push_back(AssetPolicy(*asset));
        }
        auto permissions = Json::array();
        if (!restricted.empty()) {
            if (!authority) throw CdnFault(503, "cdn.authority_unavailable");
            if (!client) {
                client = std::make_unique<httplib::Client>(authority->origin);
                ConfigureAuthorityClient(*client);
                client->set_keep_alive(true);
                headers = AuthorityHeaders(jwt, *authority);
            }
            permissions = AuthorizeBatch(*client, headers, restricted, deadline);
        }
        std::size_t permissionIndex = 0;
        for (const auto& item : batch) {
            if (item.asset->selection.visibility != Visibility::Public && permissions.at(permissionIndex++) != true) continue;
            if (!item.folder.empty() && !folders.insert(item.folder).second) continue;
            if (visible++ >= skip && entries.size() < query.perPage) {
                if (!item.folder.empty()) entries.push_back({{"kind", "folder"}, {"name", item.name}, {"path", item.folder}});
                else {
                    auto file = DescribeAsset(*item.asset);
                    file.erase("schema_version");
                    file["kind"] = "file";
                    file["name"] = item.name;
                    entries.push_back(std::move(file));
                }
            }
            if (visible > skip + query.perPage) break;
        }
    }
    return {{"schema_version", 1}, {"data", std::move(entries)}, {"pagination", {
        {"page", query.page}, {"per_page", query.perPage}, {"has_more", visible > skip + query.perPage}}}};
}

Selection ReadSelection(const httplib::Request& request) {
    static const std::regex json(R"(^application/json(?:[ \t]*;[ \t]*charset=utf-8)?$)", std::regex::icase);
    const auto encoding = request.get_header_value("Content-Encoding");
    if (request.get_header_value_count("Content-Type") != 1 ||
        !std::regex_match(request.get_header_value("Content-Type"), json) ||
        (!encoding.empty() && !EqualsIgnoreCase(encoding, "identity"))) throw CdnFault(415, "cdn.unsupported_media_type");
    try {
        const auto bounded = [](int depth, Json::parse_event_t, Json&) {
            if (depth > 2) throw CdnFault(400, "cdn.invalid_request");
            return true;
        };
        return ParseCdnSelection(Json::parse(request.body, bounded, false));
    } catch (const std::invalid_argument&) {
        throw CdnFault(400, "cdn.invalid_request");
    }
}

class Runtime final : public CdnRuntime {
public:
    Runtime(std::filesystem::path root, const std::string& pin)
        : root_(std::move(root)), index_(ReadPublishedIndex(root_, pin)),
          metadata_(std::filesystem::u8path(Environment("CELESTIA_CDN_STATE_DIRECTORY")), pin, index_), authority_(LoadAuthority()) {
        server_.new_task_queue = [] { return new httplib::ThreadPool(4, 16, 64); };
        server_.set_payload_max_length(16 * 1024);
        server_.set_keep_alive_max_count(100);
        server_.set_keep_alive_timeout(2);
        server_.set_read_timeout(4);
        server_.set_write_timeout(4);
        server_.set_tcp_nodelay(true);
        server_.set_default_headers({{"Cache-Control", "no-store"}, {"X-Content-Type-Options", "nosniff"},
            {"Content-Security-Policy", "sandbox; default-src 'none'"}});
        server_.set_pre_routing_handler(CheckRequest);
        server_.set_error_handler([](const auto&, auto& response) {
            if (!response.body.empty()) return;
            SendFault(response, CdnFault(response.status, response.status == 413 ? "cdn.request_too_large" : "cdn.invalid_request"));
        });
        server_.Get(StatusPath, [](const auto&, auto& response) {
            response.set_content(R"({"schema_version":1,"status":"ready"})", "application/json");
        });
        server_.Get(BrowsePath, [this](const auto& request, auto& response) {
            try {
                const auto query = ReadBrowseQuery(request);
                const auto bearer = request.has_header("Authorization") ? Bearer(request) : std::string{};
                response.set_header("Vary", "Authorization");
                response.set_content(Browse(query, metadata_, bearer, authority_).dump(), "application/json");
            } catch (const CdnFault& fault) {
                SendFault(response, fault);
            } catch (...) {
                SendFault(response, CdnFault(503, "cdn.unavailable"));
            }
        });
        server_.Get(ListPath, [this](const auto& request, auto& response) {
            try {
                response.set_content(index_.ListPublic(ReadListQuery(request)).dump(), "application/json");
            } catch (const CdnFault& fault) {
                SendFault(response, fault);
            } catch (...) {
                SendFault(response, CdnFault(503, "cdn.unavailable"));
            }
        });
        server_.Post(ResolvePath, [this](const auto& request, auto& response) {
            try {
                const auto selection = ReadSelection(request);
                const auto jwt = selection.visibility == Visibility::Public ? std::string{} : Bearer(request);
                const auto* asset = index_.Find(selection);
                if (!asset) throw CdnFault(404, "cdn.not_found");
                Authorize(jwt, *asset, authority_);
                response.set_content(DescribeAsset(*asset).dump(), "application/json");
            } catch (const CdnFault& fault) {
                SendFault(response, fault);
            } catch (...) {
                SendFault(response, CdnFault(503, "cdn.unavailable"));
            }
        });
        server_.Get(R"(/v1/cdn/assets/([a-f0-9]{64}))", [this](const auto& request, auto& response) {
            Serve(request, response);
        });
        const auto registryRoot = Environment("CELESTIA_CDN_REGISTRY_OBJECT_ROOT");
        const auto registryTokenFile = Environment("CELESTIA_CDN_REGISTRY_TOKEN_FILE");
        if (!registryRoot.empty() || !registryTokenFile.empty()) {
            if (registryRoot.empty() || registryTokenFile.empty()) throw std::runtime_error("Incomplete CDN registry reader configuration.");
            registryRoot_ = std::filesystem::u8path(registryRoot);
            registryToken_ = ReadAuthorityToken(std::filesystem::u8path(registryTokenFile));
            server_.Get("/v1/cdn/registry/ready", [this](const auto& request, auto& response) {
                if (!RegistryAuthorized(request)) return SendFault(response, CdnFault(403, "cdn.forbidden"));
                std::error_code error;
                if (!std::filesystem::is_directory(registryRoot_, error)) return SendFault(response, CdnFault(503, "cdn.unavailable"));
                response.set_content(R"({"status":"ready"})", "application/json");
            });
            server_.Get(R"(/v1/cdn/registry/objects/([a-f0-9]{64})/([0-9]{1,9}))",
                [this](const auto& request, auto& response) { ServeRegistry(request, response); });
        }
        if (!server_.bind_to_port(Environment("CELESTIA_CDN_BIND_ADDRESS", "127.0.0.1"), ListenPort())) {
            throw std::runtime_error("The native CDN listener could not bind.");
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
    bool RegistryAuthorized(const httplib::Request& request) const {
        if (request.get_header_value_count("Authorization") != 1) return false;
        const auto value = request.get_header_value("Authorization");
        const auto expected = "Bearer " + registryToken_;
        return value.size() == expected.size() && CRYPTO_memcmp(value.data(), expected.data(), expected.size()) == 0;
    }

    void ServeRegistry(const httplib::Request& request, httplib::Response& response) {
        if (!RegistryAuthorized(request)) return SendFault(response, CdnFault(403, "cdn.forbidden"));
        const auto sizeText = request.matches[2].str();
        std::uint64_t expectedSize{};
        const auto parsed = std::from_chars(sizeText.data(), sizeText.data() + sizeText.size(), expectedSize);
        if (parsed.ec != std::errc{} || expectedSize == 0 || expectedSize > MaximumPublishedAssetBytes) {
            return SendFault(response, CdnFault(404, "cdn.not_found"));
        }
        try {
            const auto lease = std::make_shared<AssetLease>(active_, expectedSize);
            auto bytes = ReadRegistryAsset(registryRoot_, request.matches[1].str(), expectedSize);
            const auto size = bytes.size();
            response.set_content_provider(size, "application/octet-stream",
                [lease, data = std::move(bytes)](std::size_t offset, std::size_t length, httplib::DataSink& sink) {
                    return offset <= data.size() && length <= data.size() - offset &&
                        (length == 0 || sink.write(data.data() + offset, length));
                });
        } catch (const CdnFault& fault) {
            SendFault(response, fault);
        } catch (...) {
            SendFault(response, CdnFault(404, "cdn.not_found"));
        }
    }

    void Serve(const httplib::Request& request, httplib::Response& response) {
        try {
            const auto* asset = index_.FindId(request.matches[1].str());
            if (!asset) throw CdnFault(404, "cdn.not_found");
            CheckAssetBranch(request, asset->selection);
            const auto jwt = asset->selection.visibility == Visibility::Public ? std::string{} : Bearer(request);
            Authorize(jwt, *asset, authority_);
            auto snapshot = std::make_shared<AssetSnapshot>(active_, root_, *asset);
            if (asset->selection.visibility == Visibility::Public) {
                SetCachePolicy(response, "public, max-age=31536000, immutable");
            }
            response.set_header("ETag", "\"" + asset->sha256 + "\"");
            if (asset->contentType.rfind("application/", 0) == 0 || asset->contentType == "image/svg+xml") {
                response.set_header("Content-Disposition", "attachment");
            }
            const auto size = snapshot->bytes.size();
            response.set_content_provider(size, asset->contentType,
                [snapshot = std::move(snapshot)](std::size_t offset, std::size_t length, httplib::DataSink& sink) {
                    const auto& body = snapshot->bytes;
                    return offset <= body.size() && length <= body.size() - offset &&
                        (length == 0 || sink.write(body.data() + offset, length));
                });
        } catch (const CdnFault& fault) {
            SendFault(response, fault);
        } catch (...) {
            SendFault(response, CdnFault(503, "cdn.unavailable"));
        }
    }

    const std::filesystem::path root_;
    const CdnIndex index_;
    const CdnMetadata metadata_;
    const std::optional<Authority> authority_;
    std::filesystem::path registryRoot_;
    std::string registryToken_;
    std::atomic<std::uint64_t> active_{0};
    httplib::Server server_;
    std::thread worker_;
};

} // namespace

std::unique_ptr<CdnRuntime> StartCdnRuntime() {
    const auto root = ArtifactRoot();
    const auto pin = Environment("CELESTIA_CDN_INDEX_SHA256");
    if (root.empty() && pin.empty()) return nullptr;
    auto runtime = std::make_unique<Runtime>(root, pin);
    if (!runtime->IsReady()) throw std::runtime_error("The native CDN listener could not start.");
    return runtime;
}

} // namespace NovaCDN
