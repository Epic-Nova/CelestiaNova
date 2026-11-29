#include "VerifiedArtifactTransport.h"

#include <algorithm>
#include <array>
#include <charconv>
#include <chrono>
#include <cstdlib>
#include <memory>
#include <optional>
#include <regex>
#include <stdexcept>

#if defined(_WIN32)
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <bcrypt.h>
#include <winhttp.h>
#include <vector>
#else
#include <httplib.h>
#include <openssl/evp.h>
#endif

namespace NovaArtifactTransport {
namespace {

constexpr std::size_t MaximumPackageBytes = 512u * 1024u * 1024u;
constexpr auto DownloadTimeout = std::chrono::seconds(120);

bool IsLowerHex(char value) {
    return (value >= '0' && value <= '9') || (value >= 'a' && value <= 'f');
}

struct Origin {
    std::string host;
    int port;
    bool tls;
};

std::optional<Origin> ParseOrigin(const std::string& value) {
    if (value == "http://registry:8080") {
        const auto* isolated = std::getenv("CELESTIA_PACKAGE_REGISTRY_ALLOW_ISOLATED_HTTP");
        if (isolated && (std::string_view(isolated) == "1" || std::string_view(isolated) == "true")) return Origin{"registry", 8080, false};
        return std::nullopt;
    }
    if (value.size() > 280) return std::nullopt;
    static const std::regex pattern(R"(^https://([A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?)(?::([0-9]{1,5}))?$)");
    std::smatch match;
    if (!std::regex_match(value, match, pattern)) return std::nullopt;
    const int port = match[2].matched ? std::stoi(match[2].str()) : 443;
    if (port < 1 || port > 65535) return std::nullopt;
    return Origin{match[1].str(), port, true};
}

bool IsPackagePath(const std::string& path) {
    if (path.size() > 270 || path.rfind("/packages/", 0) != 0 || path.find("..") != std::string::npos) return false;
    static const std::regex pattern(R"(^/packages/[a-z0-9][A-Za-z0-9._-]*(?:\.tgz|/[A-Za-z0-9][A-Za-z0-9._-]*\.(?:tar|tgz|zip))$)");
    return std::regex_match(path, pattern);
}

class Sha256 {
public:
    Sha256() {
#if defined(_WIN32)
        if (BCryptOpenAlgorithmProvider(&algorithm_.value, BCRYPT_SHA256_ALGORITHM, nullptr, 0) != 0) Fail();
        ULONG length = 0, size = 0;
        if (BCryptGetProperty(algorithm_.value, BCRYPT_OBJECT_LENGTH, reinterpret_cast<PUCHAR>(&length), sizeof(length), &size, 0) != 0 ||
            size != sizeof(length) || length == 0 || length > 65536) Fail();
        state_.resize(length);
        if (BCryptCreateHash(algorithm_.value, &hash_.value, state_.data(), length, nullptr, 0, 0) != 0) Fail();
#else
        if (!context_ || EVP_DigestInit_ex(context_.get(), EVP_sha256(), nullptr) != 1) Fail();
#endif
    }

    void Append(std::string_view bytes) {
#if defined(_WIN32)
        if (BCryptHashData(hash_.value, reinterpret_cast<PUCHAR>(const_cast<char*>(bytes.data())),
            static_cast<ULONG>(bytes.size()), 0) != 0) Fail();
#else
        if (EVP_DigestUpdate(context_.get(), bytes.data(), bytes.size()) != 1) Fail();
#endif
    }

    std::string Finish() {
        std::array<unsigned char, 32> digest{};
#if defined(_WIN32)
        if (BCryptFinishHash(hash_.value, digest.data(), static_cast<ULONG>(digest.size()), 0) != 0) Fail();
#else
        unsigned length = 0;
        if (EVP_DigestFinal_ex(context_.get(), digest.data(), &length) != 1 || length != digest.size()) Fail();
#endif
        constexpr auto hex = "0123456789abcdef";
        std::string result;
        result.reserve(64);
        for (const auto byte : digest) {
            result.push_back(hex[byte >> 4]);
            result.push_back(hex[byte & 15]);
        }
        return result;
    }

private:
    [[noreturn]] static void Fail() { throw std::runtime_error("SHA-256 calculation failed."); }
#if defined(_WIN32)
    struct Algorithm {
        BCRYPT_ALG_HANDLE value = nullptr;
        ~Algorithm() { if (value) BCryptCloseAlgorithmProvider(value, 0); }
    } algorithm_;
    std::vector<UCHAR> state_;
    struct Hash {
        BCRYPT_HASH_HANDLE value = nullptr;
        ~Hash() { if (value) BCryptDestroyHash(value); }
    } hash_;
#else
    std::unique_ptr<EVP_MD_CTX, decltype(&EVP_MD_CTX_free)> context_{EVP_MD_CTX_new(), EVP_MD_CTX_free};
#endif
};

#if defined(_WIN32)
struct HttpHandle {
    HINTERNET value;
    ~HttpHandle() { if (value) WinHttpCloseHandle(value); }
};

bool Receive(const Core::VerifiedArtifactRequest& request, const Origin& origin,
             const Core::IVerifiedArtifactTransport::Receiver& receive) {
    const auto deadline = std::chrono::steady_clock::now() + DownloadTimeout;
    HttpHandle session{WinHttpOpen(L"CelestiaNova-Artifact/1", WINHTTP_ACCESS_TYPE_NO_PROXY,
                                   WINHTTP_NO_PROXY_NAME, WINHTTP_NO_PROXY_BYPASS, 0)};
    if (!session.value || !WinHttpSetTimeouts(session.value, 10000, 10000, 10000, 10000)) return false;
    const std::wstring host(origin.host.begin(), origin.host.end());
    HttpHandle connection{WinHttpConnect(session.value, host.c_str(), static_cast<INTERNET_PORT>(origin.port), 0)};
    if (!connection.value) return false;
    const std::wstring path(request.packagePath.begin(), request.packagePath.end());
    HttpHandle call{WinHttpOpenRequest(connection.value, L"GET", path.c_str(), nullptr, WINHTTP_NO_REFERER,
                                       WINHTTP_DEFAULT_ACCEPT_TYPES, origin.tls ? WINHTTP_FLAG_SECURE : 0)};
    if (!call.value) return false;
    DWORD disabled = WINHTTP_DISABLE_REDIRECTS | WINHTTP_DISABLE_COOKIES | WINHTTP_DISABLE_AUTHENTICATION;
    DWORD redirects = WINHTTP_OPTION_REDIRECT_POLICY_NEVER;
    if (!WinHttpSetOption(call.value, WINHTTP_OPTION_DISABLE_FEATURE, &disabled, sizeof(disabled)) ||
        !WinHttpSetOption(call.value, WINHTTP_OPTION_REDIRECT_POLICY, &redirects, sizeof(redirects)) ||
        !WinHttpSendRequest(call.value, L"Accept-Encoding: identity\r\n", static_cast<DWORD>(-1),
                            WINHTTP_NO_REQUEST_DATA, 0, 0, 0) || !WinHttpReceiveResponse(call.value, nullptr)) return false;
    DWORD status = 0, statusSize = sizeof(status);
    if (!WinHttpQueryHeaders(call.value, WINHTTP_QUERY_STATUS_CODE | WINHTTP_QUERY_FLAG_NUMBER,
                             WINHTTP_HEADER_NAME_BY_INDEX, &status, &statusSize, WINHTTP_NO_HEADER_INDEX) || status != 200) return false;
    std::array<wchar_t, 16> encoding{};
    DWORD encodingSize = sizeof(encoding);
    if (WinHttpQueryHeaders(call.value, WINHTTP_QUERY_CONTENT_ENCODING, WINHTTP_HEADER_NAME_BY_INDEX,
                            encoding.data(), &encodingSize, WINHTTP_NO_HEADER_INDEX)) {
        if (std::wstring_view(encoding.data()) != L"identity") return false;
    } else if (GetLastError() != ERROR_WINHTTP_HEADER_NOT_FOUND) return false;
    std::array<char, 32768> buffer{};
    while (std::chrono::steady_clock::now() < deadline) {
        DWORD size = 0;
        if (!WinHttpReadData(call.value, buffer.data(), static_cast<DWORD>(buffer.size()), &size)) return false;
        if (size == 0) return true;
        if (!receive(std::string_view(buffer.data(), size))) return false;
    }
    return false;
}
#else
bool Receive(const Core::VerifiedArtifactRequest& request, const Origin&,
             const Core::IVerifiedArtifactTransport::Receiver& receive) {
    httplib::Client client(request.registryOrigin);
    if (!client.is_valid()) return false;
    client.enable_server_certificate_verification(true);
    client.enable_server_hostname_verification(true);
    client.set_follow_location(false);
    client.set_decompress(false);
    client.set_connection_timeout(10);
    client.set_read_timeout(10);
    client.set_max_timeout(std::chrono::duration_cast<std::chrono::milliseconds>(DownloadTimeout));
    client.set_payload_max_length(MaximumPackageBytes);
    const httplib::Headers headers{{"Accept-Encoding", "identity"}};
    const auto ready = [](const httplib::Response& response) {
        const auto encoding = response.get_header_value("Content-Encoding");
        return response.status == 200 && (encoding.empty() || encoding == "identity") &&
            response.get_header_value_count("Content-Encoding") <= 1 &&
            !response.has_header("Content-Range");
    };
    const auto result = client.Get(request.packagePath, headers, ready, [&](const char* bytes, std::size_t size) {
        return receive(std::string_view(bytes, size));
    });
    return result && result->status == 200;
}
#endif

} // namespace

Core::VerifiedArtifactResult Download(const Core::VerifiedArtifactRequest& request,
                                      const Core::IVerifiedArtifactTransport::Receiver& receiver) {
    try {
        const auto origin = ParseOrigin(request.registryOrigin);
        if (!origin || !IsPackagePath(request.packagePath) || !receiver ||
            request.expectedSha256.size() != 64 ||
            !std::all_of(request.expectedSha256.begin(), request.expectedSha256.end(), IsLowerHex)) {
            return {false, 0, "The registry URL, package path or trusted digest is invalid."};
        }
        Sha256 hash;
        std::size_t bytes = 0;
        if (!Receive(request, *origin, [&](std::string_view chunk) {
            if (chunk.size() > MaximumPackageBytes - bytes) return false;
            hash.Append(chunk);
            if (!receiver(chunk)) return false;
            bytes += chunk.size();
            return true;
        }) || bytes == 0) return {false, 0, "The registry did not deliver a complete package within the transfer limits."};
        if (hash.Finish() != request.expectedSha256) return {false, 0, "The package does not match the trusted SHA-256 digest."};
        return {true, bytes, {}};
    } catch (const std::exception&) {
        return {false, 0, "Verified artifact acquisition failed."};
    }
}

} // namespace NovaArtifactTransport
