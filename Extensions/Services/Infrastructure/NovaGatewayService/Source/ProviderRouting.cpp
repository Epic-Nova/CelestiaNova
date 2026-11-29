#include "ProviderRouting.h"

#include "httplib.h"
#include <openssl/crypto.h>

#include <cstdlib>
#include <fstream>
#include <regex>
#include <stdexcept>

namespace Gateway {
namespace {

constexpr auto EnsurePath = "/providers/v1/ensure";
constexpr auto HostVerifyPath = "/providers-host/v1/verify";
constexpr auto HostActionPath = "/providers-host/v1/action";
constexpr auto PasswordProvider = "com.epicnova.authentication_provider.password";
constexpr auto TotpProvider = "com.epicnova.authentication_provider.totp";
constexpr auto CredentialContract = "credential.v1";
constexpr auto CredentialPrepare = "credential.prepare";
constexpr auto RecoveryPrepareDocument = "recovery.prepare_document";
constexpr auto TotpEnrollmentBegin = "totp.enrollment.begin";
constexpr auto TotpEnrollmentConfirm = "totp.enrollment.confirm";
constexpr auto PlacementTtl = std::chrono::seconds(5);
constexpr std::size_t MaximumReply = 2048;
constexpr std::size_t MaximumDocument = 1024;
constexpr std::size_t MaximumDocumentReply = 6 * MaximumDocument + 128;
constexpr std::size_t MaximumEnrollmentBeginReply = 6 * 1024;

std::string Setting(const char* name) {
    const auto* value = std::getenv(name);
    return value ? value : "";
}

[[noreturn]] void InvalidConfiguration() {
    throw std::runtime_error("Invalid Gateway authentication provider routing configuration.");
}

[[noreturn]] void Unavailable() {
    throw Fault(503, "provider_unavailable", "The authentication provider is temporarily unavailable.");
}

std::string ReadFile(const std::string& path, std::size_t maximum) {
    std::ifstream stream(path, std::ios::binary);
    if (!stream) InvalidConfiguration();
    std::string data(maximum + 1, '\0');
    stream.read(data.data(), static_cast<std::streamsize>(data.size()));
    if (!stream.eof() || stream.bad()) InvalidConfiguration();
    data.resize(static_cast<std::size_t>(stream.gcount()));
    return data;
}

std::string Credential(const std::string& path) {
    auto token = ReadFile(path, 45);
    if (!token.empty() && token.back() == '\n') token.pop_back();
    if (!token.empty() && token.back() == '\r') token.pop_back();
    if (token.size() != 43 || !IsBase64Url(token)) InvalidConfiguration();
    return token;
}

bool AllowedOrigin(const std::string& origin, std::string_view localOrigin) {
    static const std::regex https(R"(^https://(?:[A-Za-z0-9][A-Za-z0-9.-]*|\[[0-9A-Fa-f:]+\])(?::[0-9]{1,5})?$)");
    return origin.size() <= 255 && (std::regex_match(origin, https) ||
        (Setting("GATEWAY_ALLOW_INTERNAL_HTTP") == "true" && origin == localOrigin));
}

bool Identifier(const std::string& value) {
    static const std::regex pattern(R"(^[a-z0-9][a-z0-9._:-]{0,127}$)");
    return value.size() <= 128 && std::regex_match(value, pattern);
}

bool ProviderId(const std::string& value) {
    constexpr std::string_view prefix = "com.epicnova.authentication_provider.";
    return value.size() > prefix.size() && value.compare(0, prefix.size(), prefix) == 0 && Identifier(value);
}

bool Release(const std::string& version, const std::string& digest) {
    static const std::regex release(R"(^[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*)?$)");
    return version.size() <= 64 && std::regex_match(version, release) && digest.size() == 64 &&
        digest.find_first_not_of("0123456789abcdef") == std::string::npos;
}

bool SupportsCredentialDocuments(const std::string& version) {
    static const std::regex compatible(R"(^1\.(?:[3-9]|[1-9][0-9]+)\.(?:0|[1-9][0-9]*)$)");
    return std::regex_match(version, compatible);
}

bool SupportsTotpEnrollment(const std::string& version) {
    static const std::regex compatible(R"(^1\.(?:[4-9]|[1-9][0-9]+)\.(?:0|[1-9][0-9]*)$)");
    return std::regex_match(version, compatible);
}

bool Password(const Json& password, std::size_t maximum, bool allowEmpty) {
    if (!password.is_string()) return false;
    const auto& value = password.get_ref<const std::string&>();
    return (allowEmpty || !value.empty()) && value.size() <= maximum && value.find('\0') == std::string::npos;
}

bool Document(const Json& document, bool allowEmpty = false) {
    if (!document.is_string()) return false;
    const auto& value = document.get_ref<const std::string&>();
    if (value.empty()) return allowEmpty;
    return value.size() <= MaximumDocument && Json::parse(value, nullptr, false).is_object();
}

bool CredentialVerifyFields(std::string_view provider, const Json& fields) {
    if (fields.size() != 3 || fields.at("contract_version") != CredentialContract ||
        !fields.contains("credential_document") || !Document(fields.at("credential_document"), true)) return false;
    if (provider == PasswordProvider) {
        return fields.contains("password") && Password(fields.at("password"), 2048, true);
    }
    if (provider != TotpProvider || !fields.contains("code") || !fields.at("code").is_string()) return false;
    const auto& code = fields.at("code").get_ref<const std::string&>();
    return code.size() == 6 && code.find_first_not_of("0123456789") == std::string::npos;
}

bool CredentialVerifyReply(std::string_view provider, const Json& reply) {
    if (!reply.is_object() || reply.size() != 2 || !reply.contains("verified") || !reply.at("verified").is_boolean() ||
        !reply.contains("replacement_document")) return false;
    const auto& replacement = reply.at("replacement_document");
    if (reply.at("verified") == false) return replacement.is_null();
    return replacement.is_null() ? provider == PasswordProvider : Document(replacement);
}

bool RecoveryToken(const Json& token) {
    return token.is_string() && token.get_ref<const std::string&>().size() == 43 && IsBase64Url(token.get_ref<const std::string&>());
}

bool RecoveryDigest(const Json& digest) {
    if (!digest.is_string()) return false;
    const auto& value = digest.get_ref<const std::string&>();
    return value.size() == 64 && value.find_first_not_of("0123456789abcdef") == std::string::npos;
}

bool IsTotpEnrollmentAction(std::string_view action) {
    return action == TotpEnrollmentBegin || action == TotpEnrollmentConfirm;
}

bool EnrollmentFields(std::string_view action, const Json& fields) {
    if (!fields.contains("enrollment_binding") || !RecoveryToken(fields.at("enrollment_binding"))) return false;
    if (action == TotpEnrollmentBegin) {
        return fields.size() == 2 && fields.contains("account_label") && Password(fields.at("account_label"), 64, false);
    }
    if (fields.size() != 3 || !fields.contains("pending_document") || !Document(fields.at("pending_document")) ||
        !fields.contains("code") || !fields.at("code").is_string()) return false;
    const auto& code = fields.at("code").get_ref<const std::string&>();
    return code.size() == 6 && code.find_first_not_of("0123456789") == std::string::npos;
}

bool EnrollmentBeginReply(const Json& result) {
    if (!result.is_object() || result.size() != 3 || !Document(result.at("pending_document")) ||
        !result.at("expires_in").is_number_integer() || result.at("expires_in") != 900) return false;
    const auto& qr = result.at("qr");
    if (!qr.is_object() || qr.size() != 2 || !qr.at("size").is_number_integer() || qr.at("size") < 21 ||
        qr.at("size") > 69 || !qr.at("modules").is_string()) return false;
    const auto width = qr.at("size").get<std::size_t>();
    const auto& modules = qr.at("modules").get_ref<const std::string&>();
    return (width - 21) % 4 == 0 && modules.size() == width * width &&
        modules.find_first_not_of("01") == std::string::npos;
}

bool IsDocumentAction(std::string_view action) {
    return action == CredentialPrepare || action == RecoveryPrepareDocument;
}

bool ProviderActionFields(std::string_view action, const Json& fields) {
    if (!fields.is_object()) return false;
    if (action == "recovery.issue") return fields.empty();
    if (action == CredentialPrepare) {
        return fields.size() == 1 && fields.contains("password") && Password(fields.at("password"), 72, false);
    }
    if (!fields.contains("token") || !RecoveryToken(fields.at("token"))) return false;
    if (action == "recovery.digest") return fields.size() == 1;
    return (action == "recovery.prepare" || action == RecoveryPrepareDocument) && fields.size() == 3 &&
        fields.contains("expected_digest") && RecoveryDigest(fields.at("expected_digest")) &&
        fields.contains("password") && Password(fields.at("password"), 72, false);
}

bool ProviderActionReply(std::string_view action, const Json& result) {
    if (!result.is_object()) return false;
    if (action == "recovery.issue") {
        return result.size() == 3 && RecoveryToken(result.at("token")) && RecoveryDigest(result.at("token_digest")) &&
            result.at("expires_in").is_number_integer() && result.at("expires_in") == 900;
    }
    if (action == "recovery.digest") return result.size() == 1 && RecoveryDigest(result.at("token_digest"));
    if (result.size() != 2 || !result.at("valid").is_boolean()) return false;
    if (IsDocumentAction(action)) {
        const auto& replacement = result.at("replacement_document");
        return result.at("valid") == true ? Document(replacement) : replacement.is_null();
    }
    const auto& hash = result.at("password_hash");
    if (result.at("valid") == false) return hash.is_null();
    static const std::regex bcrypt(R"(^\$2y\$12\$[A-Za-z0-9./]{53}$)");
    return hash.is_string() && std::regex_match(hash.get_ref<const std::string&>(), bcrypt);
}

Json Parse(const std::string& payload) {
    return Json::parse(payload, [](int depth, Json::parse_event_t, Json&) {
        if (depth > 4) throw std::invalid_argument("Invalid provider JSON depth.");
        return true;
    }, false);
}

} // namespace

ProviderRouting::ProviderRouting() {
    const auto origin = Setting("GATEWAY_PROVIDER_PRIMARY_ORIGIN");
    if (origin.empty()) return;
    if (!AllowedOrigin(origin, "http://celestia-primary:8093")) InvalidConfiguration();

    parentCredential_ = "Bearer " + Credential(Setting("GATEWAY_PROVIDER_PARENT_TOKEN_FILE"));
    primary_ = Target{origin, Credential(Setting("GATEWAY_PROVIDER_PRIMARY_TOKEN_FILE")),
        Setting("GATEWAY_PROVIDER_PRIMARY_CA_FILE")};

    const auto document = Parse(ReadFile(Setting("GATEWAY_PROVIDER_HOSTS_FILE"), 32'768));
    if (!document.is_object() || document.size() != 2 || document.value("schema_version", 0) != 1 ||
        !document.contains("hosts") || !document.at("hosts").is_array() || document.at("hosts").empty() ||
        document.at("hosts").size() > 64) InvalidConfiguration();

    for (const auto& entry : document.at("hosts")) {
        if (!entry.is_object() || entry.size() != (entry.contains("ca_file") ? 4 : 3)) InvalidConfiguration();
        const auto id = entry.at("host_id").get<std::string>();
        const auto target = entry.at("origin").get<std::string>();
        if (!Identifier(id) || !AllowedOrigin(target, "http://provider-host:8094") ||
            !hosts_.emplace(id, Target{target, Credential(entry.at("token_file").get<std::string>()),
                entry.value("ca_file", std::string{})}).second) InvalidConfiguration();
    }
}

void ProviderRouting::Authorize(std::string_view authorization) const {
    if (!primary_) throw Fault(404, "unknown_route", "The endpoint does not exist.");
    if (authorization.size() != parentCredential_.size() ||
        CRYPTO_memcmp(authorization.data(), parentCredential_.data(), parentCredential_.size()) != 0) {
        throw Fault(401, "unauthenticated", "An authenticated parent invoker is required.");
    }
}

Json ProviderRouting::Post(const Target& target, const char* path, const Json& payload, std::size_t maximumReply) {
    httplib::Client client(target.origin);
    if (!client.is_valid()) Unavailable();
    client.enable_server_certificate_verification(true);
    client.enable_server_hostname_verification(true);
    if (!target.caFile.empty()) client.set_ca_cert_path(target.caFile.c_str());
    client.set_follow_location(false);
    client.set_connection_timeout(0, 500'000);
    client.set_read_timeout(1, 750'000);
    client.set_write_timeout(0, 500'000);
    client.set_max_timeout(std::chrono::milliseconds(1800));
    client.set_payload_max_length(maximumReply);

    const auto result = client.Post(path, {
        {"Authorization", "Bearer " + target.credential}, {"Accept", "application/json"},
    }, payload.dump(), "application/json");
    if (!result || result->status != 200 || result->body.size() > maximumReply) Unavailable();
    return Parse(result->body);
}

ProviderRouting::Placement ProviderRouting::Resolve(const std::string& provider) {
    const auto now = std::chrono::steady_clock::now();
    {
        std::lock_guard guard(mutex_);
        const auto found = placements_.find(provider);
        if (found != placements_.end() && found->second.expires > now) return found->second;
    }

    const auto response = Post(*primary_, EnsurePath, {{"provider_id", provider}}, MaximumReply);
    if (!response.is_object() || response.size() != 5 || response.value("state", "") != "ready" ||
        response.value("provider_id", "") != provider) Unavailable();
    Placement placement{response.at("host_id").get<std::string>(), response.at("version").get<std::string>(),
        response.at("sha256").get<std::string>(), now + PlacementTtl};
    if (hosts_.find(placement.host) == hosts_.end() || !Release(placement.version, placement.sha256)) Unavailable();

    std::lock_guard guard(mutex_);
    for (auto it = placements_.begin(); it != placements_.end();) {
        if (it->second.expires <= now) it = placements_.erase(it);
        else ++it;
    }
    if (placements_.size() < 128) placements_.insert_or_assign(provider, placement);
    return placement;
}

Json ProviderRouting::Verify(const Json& request) {
    const auto valid = request.is_object() && request.size() == 2 && request.contains("provider_id") &&
        request.at("provider_id").is_string() && ProviderId(request.at("provider_id").get_ref<const std::string&>()) &&
        request.contains("fields") && request.at("fields").is_object() && !request.at("fields").empty() &&
        request.at("fields").size() <= 12 && request.at("fields").dump().size() <= 8'192;
    if (!valid) throw Fault(422, "invalid_provider_request", "The provider invocation is invalid.");

    const auto provider = request.at("provider_id").get<std::string>();
    const auto& fields = request.at("fields");
    const bool documentContract = fields.contains("contract_version");
    if ((documentContract && !CredentialVerifyFields(provider, fields)) ||
        (!documentContract && fields.contains("credential_document"))) {
        throw Fault(422, "invalid_provider_request", "The provider invocation is invalid.");
    }
    try {
        const auto placement = Resolve(provider);
        if (documentContract && !SupportsCredentialDocuments(placement.version)) Unavailable();
        const auto result = Post(hosts_.at(placement.host), HostVerifyPath, {{"parent_invoker", "auth-api"},
            {"provider_id", provider}, {"version", placement.version}, {"sha256", placement.sha256},
            {"fields", fields}}, documentContract ? MaximumDocumentReply : MaximumReply);
        if (documentContract) {
            if (!CredentialVerifyReply(provider, result) || (fields.at("credential_document") == "" &&
                result.at("verified") == true)) Unavailable();
            return result;
        }
        if (!result.is_object() || result.size() != 2 || !result.at("verified").is_boolean() ||
            (!result.at("timestep").is_null() && !result.at("timestep").is_number_integer())) Unavailable();
        return result;
    } catch (...) {
        std::lock_guard guard(mutex_);
        placements_.erase(provider);
        Unavailable();
    }
}

Json ProviderRouting::Perform(const Json& request) {
    if (!request.is_object() || request.size() != 3 || !request.contains("provider_id") || !request.at("provider_id").is_string() ||
        !request.contains("action") || !request.at("action").is_string() || !request.contains("fields") || !request.at("fields").is_object()) {
        throw Fault(422, "invalid_provider_request", "The provider action invocation is invalid.");
    }
    const auto& action = request.at("action").get_ref<const std::string&>();
    const auto& provider = request.at("provider_id").get_ref<const std::string&>();
    const auto& fields = request.at("fields");
    const bool enrollment = IsTotpEnrollmentAction(action);
    const bool valid = enrollment ? provider == TotpProvider && EnrollmentFields(action, fields)
                                  : provider == PasswordProvider && ProviderActionFields(action, fields);
    if (!valid) throw Fault(422, "invalid_provider_request", "The provider action invocation is invalid.");
    const bool documentContract = IsDocumentAction(action);
    try {
        const auto placement = Resolve(provider);
        if ((enrollment && !SupportsTotpEnrollment(placement.version)) ||
            (documentContract && !SupportsCredentialDocuments(placement.version))) Unavailable();
        auto maximumReply = documentContract || action == TotpEnrollmentConfirm ? MaximumDocumentReply : MaximumReply;
        if (action == TotpEnrollmentBegin) maximumReply = MaximumEnrollmentBeginReply;
        const auto result = Post(hosts_.at(placement.host), HostActionPath, {{"parent_invoker", "auth-api"},
            {"provider_id", provider}, {"version", placement.version}, {"sha256", placement.sha256},
            {"action", action}, {"fields", fields}}, maximumReply);
        const bool validReply = action == TotpEnrollmentBegin ? EnrollmentBeginReply(result)
            : action == TotpEnrollmentConfirm ? CredentialVerifyReply(provider, result) : ProviderActionReply(action, result);
        if (!validReply) Unavailable();
        return result;
    } catch (...) {
        std::lock_guard guard(mutex_);
        placements_.erase(provider);
        Unavailable();
    }
}

} // namespace Gateway
