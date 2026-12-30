#include "KeyForge.h"
#include "ServiceSeed.h"
#include "CertificateStore.h"
#include "ProtectedDownload.h"
#include <iostream>
#include "SigningMaterial.h"
#include "WorkloadCrypto.h"
#include "WorkloadService.h"
#include "OperatorSessionStore.h"

#include "Core/NovaLog.h"
#include "Core/ProgressTracker.h"
#include "Core/ExtensionRegistry.h"
#include "IHTTPAgent.h"
#include "Utils/LocalAgentEndpointPolicy.h"
#include "Utils/PrivateDirectory.h"

#include <algorithm>
#include <atomic>
#include <cctype>
#include <filesystem>
#include <fstream>
#include <optional>
#include <sstream>
#include <string_view>
#include <cstdlib>
#include <chrono>
#include <ctime>
#include <iomanip>
#include <cwctype>
#include <json.hpp>

#ifndef _WIN32
#include <sys/stat.h>
#endif

#ifdef _WIN32
#include <windows.h>
#include <wincrypt.h>
#include <winhttp.h>
#endif

namespace {

// An isolated client check must never touch a developer's real desktop vault.
// In particular, changing HOME does not isolate the login keychain on macOS.
bool DesktopSessionDisabled() {
    const auto* value = std::getenv("CELESTIA_DISABLE_DESKTOP_SESSION");
    return value && std::string_view(value) == "1";
}

std::string MeasurementTimeUtc() {
    const auto now = std::chrono::system_clock::to_time_t(std::chrono::system_clock::now());
    std::tm utc{};
#ifdef _WIN32
    gmtime_s(&utc, &now);
#else
    gmtime_r(&now, &utc);
#endif
    std::ostringstream output;
    output << std::put_time(&utc, "%Y-%m-%dT%H:%M:%SZ");
    return output.str();
}

bool IsSafeIdentifier(const std::string& value) {
    return !value.empty() && value.size() <= 96 && std::all_of(value.begin(), value.end(), [](unsigned char character) {
        return std::islower(character) || std::isdigit(character) || character == '.' || character == '_' || character == '-';
    });
}

bool IsSafeOAuthMetadata(const std::string& value) {
    return !value.empty() && value.size() <= 96 && std::all_of(value.begin(), value.end(), [](unsigned char character) {
        return std::islower(character) || std::isdigit(character) || character == '.' || character == '_' ||
            character == '-' || character == ':';
    });
}

bool IsKeyForgeReference(const std::string& value) {
    constexpr const char* prefix = "keyforge://";
    if (value.rfind(prefix, 0) != 0 || value.size() <= std::string(prefix).size()) {
        return false;
    }
    return std::all_of(value.begin() + static_cast<std::string::difference_type>(std::string(prefix).size()), value.end(),
        [](unsigned char character) {
            return std::isalnum(character) || character == '.' || character == '_' || character == '-' || character == '/';
        });
}

bool IsSafeEnvironmentKey(const std::string& value) {
    return !value.empty() && value.size() <= 128 && std::all_of(value.begin(), value.end(), [](unsigned char character) {
        return std::isupper(character) || std::isdigit(character) || character == '_';
    });
}

bool IsSingleLineText(const std::string& value) {
    return value.find_first_of("\r\n\0", 0, 3) == std::string::npos;
}

bool IsSafeReleasePath(const std::string& value) {
    return value.rfind("/", 0) == 0 && value.find("..") == std::string::npos &&
        IsSingleLineText(value);
}

bool IsExplicitLocalTestAuthApiUrl(const std::string& value) {
    const auto* localTestMode = std::getenv("CELESTIA_LOCAL_TEST_MODE");
    const auto* configuredBase = std::getenv("CELESTIA_AUTH_API_BASE_URL");
    if (!localTestMode || std::string(localTestMode) != "1" || !configuredBase || !*configuredBase) return false;
    const std::string base(configuredBase);
    return base.rfind("http://", 0) == 0 && value.rfind(base + "/api/v1/", 0) == 0 &&
        value.find_first_of("\r\n") == std::string::npos;
}

bool IsAllowedOAuthEndpoint(const std::string& value) {
    return value.rfind("https://", 0) == 0 || IsExplicitLocalTestAuthApiUrl(value);
}

std::string ReferenceKey(const std::string& reference) {
    return reference.substr(std::string("keyforge://").size());
}

std::filesystem::path LocalVaultConfigPath() {
    const auto relative = std::filesystem::path("Configs") / "KeyForge" / "LocalVault.json";
    const auto current = std::filesystem::current_path();
    if (std::filesystem::is_regular_file(current / relative)) return current / relative;
    if (std::filesystem::is_regular_file(current.parent_path() / relative)) return current.parent_path() / relative;
    return current / relative;
}

std::string CredentialFileName(const std::string& reference) {
    std::string name = ReferenceKey(reference);
    for (char& character : name) {
        if (character == '/') character = '-';
    }
    return name;
}

// The vault file is a sequence of DPAPI-protected values.  Names remain only
// as DPAPI-protected data too, so an offline reader cannot enumerate secret
// identities.  The user/machine binding is intentionally CurrentUser.
#ifdef _WIN32
class ScopedVaultLock {
public:
    explicit ScopedVaultLock(const std::string& vaultPath) {
        std::uint64_t hash = 14695981039346656037ULL;
        for (const auto character : std::filesystem::path(vaultPath).generic_wstring()) {
            const auto normalized = static_cast<std::uint32_t>(std::towlower(character));
            for (unsigned int shift = 0; shift < 32; shift += 8) {
                hash ^= (normalized >> shift) & 0xffU;
                hash *= 1099511628211ULL;
            }
        }
        std::wostringstream name;
        name << L"Global\\CelestiaNova.KeyForge.Vault." << std::hex << hash;
        Mutex_ = CreateMutexW(nullptr, FALSE, name.str().c_str());
        if (Mutex_) {
            const auto result = WaitForSingleObject(Mutex_, 5000);
            Owned_ = result == WAIT_OBJECT_0 || result == WAIT_ABANDONED;
        }
    }
    ScopedVaultLock(const ScopedVaultLock&) = delete;
    ScopedVaultLock& operator=(const ScopedVaultLock&) = delete;
    ~ScopedVaultLock() {
        if (Owned_) ReleaseMutex(Mutex_);
        if (Mutex_) CloseHandle(Mutex_);
    }
    bool IsOwned() const { return Owned_; }
private:
    HANDLE Mutex_ = nullptr;
    bool Owned_ = false;
};

bool Protect(const std::string& plain, std::vector<unsigned char>& protectedValue) {
    DATA_BLOB input{static_cast<DWORD>(plain.size()), reinterpret_cast<BYTE*>(const_cast<char*>(plain.data()))};
    DATA_BLOB output{};
    if (!CryptProtectData(&input, L"CelestiaNova.KeyForge.v1", nullptr, nullptr, nullptr,
                          CRYPTPROTECT_UI_FORBIDDEN, &output)) return false;
    protectedValue.assign(output.pbData, output.pbData + output.cbData);
    LocalFree(output.pbData);
    return true;
}
bool Unprotect(const std::vector<unsigned char>& encrypted, std::string& plain) {
    DATA_BLOB input{static_cast<DWORD>(encrypted.size()), const_cast<BYTE*>(encrypted.data())};
    DATA_BLOB output{};
    if (!CryptUnprotectData(&input, nullptr, nullptr, nullptr, nullptr, CRYPTPROTECT_UI_FORBIDDEN, &output)) return false;
    plain.assign(reinterpret_cast<const char*>(output.pbData), output.cbData);
    LocalFree(output.pbData);
    return true;
}
void WriteU32(std::ostream& out, std::uint32_t value) { out.write(reinterpret_cast<const char*>(&value), sizeof(value)); }
bool ReadU32(std::istream& in, std::uint32_t& value) { return static_cast<bool>(in.read(reinterpret_cast<char*>(&value), sizeof(value))); }

std::optional<std::string> JsonString(const std::string& json, const std::string& key) {
    try {
        const auto parsed = nlohmann::json::parse(json);
        const auto value = parsed.find(key);
        if (value != parsed.end() && value->is_string()) return value->get<std::string>();
    } catch (...) {}
    return std::nullopt;
}

std::optional<std::string> OutputValue(const std::string& output, const std::string& label) {
    if (const auto json = JsonString(output, label); json) return json;
    const std::string humanLabel = label == "client_id" ? "Client ID:" : "Client Secret:";
    const auto at = output.find(humanLabel); if (at == std::string::npos) return std::nullopt;
    const auto begin = output.find_first_not_of(" \t", at + humanLabel.size());
    const auto end = output.find_first_of("\r\n", begin);
    return begin == std::string::npos ? std::nullopt : std::optional<std::string>(output.substr(begin, end - begin));
}

std::optional<unsigned short> JsonPort(const std::string& json) {
    const auto at=json.find("\"port\""); if (at==std::string::npos) return std::nullopt;
    const auto colon=json.find(':',at); if (colon==std::string::npos) return std::nullopt;
    const auto first=json.find_first_of("0123456789",colon); if(first==std::string::npos) return std::nullopt;
    const auto last=json.find_first_not_of("0123456789",first); const auto value=std::stoul(json.substr(first,last-first));
    return value>0 && value<=65535 ? std::optional<unsigned short>(static_cast<unsigned short>(value)) : std::nullopt;
}

std::string EncodeFormValue(const std::string& value) {
    static constexpr char Hex[] = "0123456789ABCDEF";
    std::string encoded;
    for (const unsigned char character : value) {
        if (std::isalnum(character) || character == '-' || character == '_' || character == '.') {
            encoded += static_cast<char>(character);
        } else {
            encoded += '%';
            encoded += Hex[character >> 4];
            encoded += Hex[character & 15];
        }
    }
    return encoded;
}

std::optional<std::string> HttpPostForm(const std::string& url, const std::string& form, const std::string& additionalHeaders) {
    const bool isHttps = url.rfind("https://", 0) == 0;
    // The only plaintext exception is the exact endpoint explicitly selected
    // by a local test operator. Production never enables this switch.
    if ((!isHttps && !IsExplicitLocalTestAuthApiUrl(url)) || url.size() > 2048 || form.size() > 16384) return std::nullopt;
    URL_COMPONENTSW parts{}; parts.dwStructSize = sizeof(parts); parts.dwSchemeLength = parts.dwHostNameLength = parts.dwUrlPathLength = static_cast<DWORD>(-1);
    const std::wstring wideUrl(url.begin(), url.end());
    if (!WinHttpCrackUrl(wideUrl.c_str(), 0, 0, &parts)) return std::nullopt;
    const std::wstring host(parts.lpszHostName, parts.dwHostNameLength);
    const std::wstring path(parts.lpszUrlPath, parts.dwUrlPathLength);
    HINTERNET session = WinHttpOpen(L"CelestiaNova-KeyForge/1", WINHTTP_ACCESS_TYPE_DEFAULT_PROXY, nullptr, nullptr, 0);
    if (!session) return std::nullopt;
    if (!WinHttpSetTimeouts(session, 5000, 5000, 5000, 5000)) {
        WinHttpCloseHandle(session);
        return std::nullopt;
    }
    HINTERNET connection = WinHttpConnect(session, host.c_str(), parts.nPort, 0);
    HINTERNET request = connection ? WinHttpOpenRequest(connection, L"POST", path.c_str(), nullptr, WINHTTP_NO_REFERER, WINHTTP_DEFAULT_ACCEPT_TYPES, isHttps ? WINHTTP_FLAG_SECURE : 0) : nullptr;
    const DWORD disabledFeatures = WINHTTP_DISABLE_REDIRECTS;
    const bool configured = request && WinHttpSetOption(request, WINHTTP_OPTION_DISABLE_FEATURE,
        const_cast<DWORD*>(&disabledFeatures), sizeof(disabledFeatures));
    std::wstring headers = L"Content-Type: application/x-www-form-urlencoded\r\nAccept: application/json\r\n";
    if (!additionalHeaders.empty()) headers += std::wstring(additionalHeaders.begin(), additionalHeaders.end());
    BOOL sent = configured && WinHttpSendRequest(request, headers.c_str(), static_cast<DWORD>(headers.size()), const_cast<char*>(form.data()), static_cast<DWORD>(form.size()), static_cast<DWORD>(form.size()), 0) && WinHttpReceiveResponse(request, nullptr);
    std::string response;
    while (sent) {
        DWORD available = 0;
        if (!WinHttpQueryDataAvailable(request, &available)) { sent = FALSE; break; }
        if (!available) break;
        if (available > 65536 - response.size()) { sent = FALSE; break; }
        const auto old = response.size();
        response.resize(old + available);
        DWORD received = 0;
        if (!WinHttpReadData(request, response.data() + old, available, &received)) { sent = FALSE; break; }
        response.resize(old + received);
    }
    if (request) WinHttpCloseHandle(request); if (connection) WinHttpCloseHandle(connection); WinHttpCloseHandle(session);
    return sent ? std::optional<std::string>(response) : std::nullopt;
}

bool WriteRemoteEnvironment(const std::string& targetId, const std::string& remotePath, const std::string& contents) {
    const auto targetsRoot = std::filesystem::current_path() / "Content" / "RemoteTargets";
    std::string target;
    for (const auto& candidate : std::filesystem::directory_iterator(targetsRoot)) {
        if (!candidate.is_regular_file() || candidate.path().extension() != ".json") continue;
        std::ifstream targetFile(candidate.path()); std::string parsed((std::istreambuf_iterator<char>(targetFile)), {});
        if (JsonString(parsed,"id").value_or("") == targetId) { target=std::move(parsed); break; }
    }
    const auto host = JsonString(target, "host"); const auto user = JsonString(target, "user");
    const auto knownHosts = JsonString(target, "knownHostsFile");
    const auto port=JsonPort(target);
    if (!host || !user || !knownHosts || !port || !IsSafeIdentifier(targetId) || remotePath.find('\'') != std::string::npos) return false;
    const auto knownPath = (std::filesystem::current_path() / *knownHosts).string();
    if (!std::filesystem::is_regular_file(knownPath)) return false;
    // Secret bytes travel only through the child stdin pipe. They are absent
    // from its command line, console output, environment and Nova logs.
    std::string command = "ssh.exe -o BatchMode=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=\"" + knownPath +
        "\" -p " + std::to_string(*port) + " \"" + *user + "@" + *host + "\" \"umask 077; cat > '" + remotePath + "' && chmod 600 '" + remotePath + "'\"";
    SECURITY_ATTRIBUTES attributes{sizeof(attributes), nullptr, TRUE}; HANDLE readPipe=nullptr, writePipe=nullptr;
    if (!CreatePipe(&readPipe,&writePipe,&attributes,0)) return false;
    SetHandleInformation(writePipe, HANDLE_FLAG_INHERIT, 0);
    STARTUPINFOA startup{}; startup.cb=sizeof(startup); startup.dwFlags=STARTF_USESTDHANDLES; startup.hStdInput=readPipe; startup.hStdOutput=GetStdHandle(STD_OUTPUT_HANDLE); startup.hStdError=GetStdHandle(STD_ERROR_HANDLE);
    PROCESS_INFORMATION process{}; std::vector<char> mutableCommand(command.begin(),command.end()); mutableCommand.push_back('\0');
    const BOOL created=CreateProcessA(nullptr,mutableCommand.data(),nullptr,nullptr,TRUE,CREATE_NO_WINDOW,nullptr,nullptr,&startup,&process);
    CloseHandle(readPipe); if (!created) { CloseHandle(writePipe); return false; }
    DWORD written=0; const BOOL writtenOk=WriteFile(writePipe,contents.data(),static_cast<DWORD>(contents.size()),&written,nullptr); CloseHandle(writePipe);
    WaitForSingleObject(process.hProcess, 30000); DWORD exitCode=1; GetExitCodeProcess(process.hProcess,&exitCode); CloseHandle(process.hThread); CloseHandle(process.hProcess);
    return writtenOk && written==contents.size() && exitCode==0;
}
#endif

} // namespace

KeyForgeModule::KeyForgeModule() {}
KeyForgeModule::~KeyForgeModule() {}

std::optional<Core::PkceChallenge> KeyForgeModule::GeneratePkceChallenge() const {
    using namespace KeyForge::Workload;
    try {
        auto verifier = RandomBase64Url(32);
        const auto digest = DigestSha256(verifier);
        auto challenge = EncodeBase64Url({digest.data(), digest.size()});
        return Core::PkceChallenge{std::move(verifier), std::move(challenge)};
    } catch (...) {
        return std::nullopt;
    }
}

void KeyForgeModule::StartupModule() {
    OAuthTokens_ = std::make_shared<KeyForge::OAuthAccessTokenCache>();
    try {
        const auto workload = KeyForge::WorkloadService::StartFromEnvironment();
        std::atomic_store(&WorkloadService_, workload);
        if (workload) NOVA_LOG("[KeyForge] Native workload listener started.", LogType::Log);
    } catch (...) {
        NOVA_LOG("[KeyForge] Native workload listener unavailable; workload access is fail-closed.", LogType::Warning);
    }
#ifdef _WIN32
    std::error_code error;
    const auto vault = VaultPath();
    if (vault.empty()) {
        NOVA_LOG("[KeyForge] Invalid vault path configuration; vault is fail-closed.", LogType::Warning);
        return;
    }
    std::filesystem::create_directories(std::filesystem::path(vault).parent_path(), error);
    NOVA_LOG(error ? "[KeyForge] DPAPI vault directory unavailable; vault is fail-closed." : "[KeyForge] Windows DPAPI vault backend ready.", error ? LogType::Warning : LogType::Log);
#else
    const char* credentialDirectory = std::getenv("CREDENTIALS_DIRECTORY");
    NOVA_LOG(credentialDirectory && credentialDirectory[0]
        ? "[KeyForge] Linux systemd credential vault backend ready."
        : "[KeyForge] Linux credential directory is absent; vault is fail-closed.",
        credentialDirectory && credentialDirectory[0] ? LogType::Log : LogType::Warning);
#endif
}

void KeyForgeModule::ShutdownModule() {
    std::atomic_store(&WorkloadService_, std::shared_ptr<KeyForge::WorkloadService>{});
    if (OAuthTokens_) OAuthTokens_->Stop();
    NOVA_LOG("[KeyForge] ShutdownModule called", LogType::Log);
}

std::vector<Core::FExtensionCliArgDescriptor> KeyForgeModule::GetCliArgDescriptors() const {
    return {
#ifndef _WIN32
        {"keyforge-protect", "Seal an approved per-device WireGuard client profile.", true},
        {"keyforge-download", "Redeem a signed one-time download grant.", true},
        {"keyforge-ca", "Manage the internal server CA with init, adopt, fingerprint, reset-<sha256>, certificate, list or crl.", true},
        {"keyforge-piv", "Inspect or provision one YubiKey PIV slot from a private JSON request.", true},
#ifdef __linux__
        {"keyforge-seed", "Prepare private service credentials and native database provisioning files.", true},
#endif
        {"keyforge-client", "Ensure a dedicated internal mTLS client certificate for a DNS hostname.", true},
        {"keyforge-internal", "Ensure an internal server certificate for a DNS hostname.", true},
        {"keyforge-public", "Request a trusted public certificate using the configured issuer.", true},
        {"keyforge-import", "Import a verified external certificate for a DNS hostname.", true},
        {"keyforge-export", "Return certificate and public key for scope/hostname.", true},
        {"keyforge-renew", "Rotate the server certificate for scope/hostname.", true},
        {"keyforge-revoke", "Revoke an internal issuance ID and update the CRL.", true},
#endif
        {"keyforge-provision-signing", "Provision protected Auth API signing material in the supplied runtime directory.", true}};
}

KeyForge::CertificateFiles KeyForgeModule::EnsureCertificate(const std::string& scope, const std::string& hostname) {
#ifndef _WIN32
    return KeyForge::ResolveCertificate(scope, hostname, [this] {
        return ReadSecret("keyforge://pki/ca-password", SecretScope::Pki).value_or("");
    });
#else
    throw std::runtime_error("Managed server certificates require a POSIX host.");
#endif
}

void KeyForgeModule::ApplyCliArgs(const std::vector<Core::FExtensionCliArg>& args) {
    if (args.size() != 1) {
        Core::ProgressTracker::Publish({"keyforge", "keyforge", "Supply one KeyForge command.", 100, false, true});
        return;
    }
#ifdef __linux__
    if (args.front().Flag == "keyforge-seed") {
        try {
            std::cout << KeyForge::SeedService(args.front().Value) << '\n';
            Core::ProgressTracker::Publish({"keyforge-seed", "keyforge", "Service seed prepared.", 100, false, false});
        } catch (const std::exception& error) {
            std::cout << nlohmann::json{{"status", "failed"}, {"error", error.what()}}.dump() << '\n';
            Core::ProgressTracker::Publish({"keyforge-seed", "keyforge", "Service seed failed.", 100, false, true});
        }
        return;
    }
#endif
#ifndef _WIN32
    if (args.front().Flag != "keyforge-provision-signing") {
        try {
            if (args.front().Flag == "keyforge-protect" || args.front().Flag == "keyforge-download") {
                std::cout << KeyForge::ProtectedDownload(args.front().Flag == "keyforge-protect", args.front().Value,
                    [this](const std::string& resource) {
                        return ReadSecret("keyforge://pki/download-" + resource, SecretScope::Pki).value_or("");
                    }) << '\n';
            } else std::cout << KeyForge::CertificateCommand(args.front().Flag, args.front().Value, [this] {
                return ReadSecret("keyforge://pki/ca-password", SecretScope::Pki).value_or("");
            }) << '\n';
            Core::ProgressTracker::Publish({"keyforge-tls", "keyforge", "Certificate operation completed.", 100, false, false});
        } catch (const std::exception& error) {
            std::cout << nlohmann::json{{"status", "failed"}, {"error", error.what()}}.dump() << '\n';
            Core::ProgressTracker::Publish({"keyforge-tls", "keyforge", "Certificate operation failed.", 100, false, true});
        }
        return;
    }
#endif
    for (const auto& arg : args) {
        if (arg.Flag != "keyforge-provision-signing") continue;
        try {
            KeyForge::ProvisionSigningMaterial(std::filesystem::path(arg.Value));
            Core::ProgressTracker::Publish({"keyforge-signing", "keyforge", "Signing material provisioned", 100, false, false});
        } catch (...) {
            NOVA_LOG("[KeyForge] Signing material could not be provisioned.", LogType::Error);
            Core::ProgressTracker::Publish({"keyforge-signing", "keyforge", "Signing material provisioning failed", 100, false, true});
        }
    }
}

Core::NovaCapabilityDescriptor KeyForgeModule::GetCapabilityDescriptor() const {
    Core::NovaCapabilityDescriptor descriptor;
    descriptor.providerId = "keyforge";
    descriptor.displayName = "KeyForge";
    descriptor.description = "Protected credential vault, OAuth request broker, and Shard workload authority.";
    descriptor.serviceCapabilities = {"identity.credentials.protected", "identity.oauth.broker", "identity.device.authorize",
        "identity.workload.authority", "identity.workload.kvs", "tls.internal", "tls.public", "tls.export", "tls.revoke"};
#ifdef NOVA_YKPIV
    descriptor.serviceCapabilities.push_back("pki.piv");
#endif
#ifdef __linux__
    descriptor.serviceCapabilities.push_back("identity.service.seed");
#endif
    return descriptor;
}

Core::NovaHealthSnapshot KeyForgeModule::GetHealthSnapshot() const {
    Core::NovaHealthSnapshot health;
    health.updatedAtUtc = MeasurementTimeUtc();
    health.status = "degraded";
    health.summary = "Protected bootstrap credential is unavailable; identity operations fail closed.";
    if (const char* workloadPath = std::getenv("KEYFORGE_STATE_PATH"); workloadPath && *workloadPath) {
        const auto workload = std::atomic_load(&WorkloadService_);
        if (workload && workload->IsRunning()) {
            health.status = "healthy";
            health.summary = "Shard workload authority is listening.";
        } else {
            health.summary = "Configured Shard workload authority is unavailable.";
        }
        return health;
    }
    try {
        std::string reference = "keyforge://bootstrap/auth-api/provisioning";
        if (std::ifstream input(LocalVaultConfigPath()); input) {
            const auto config = nlohmann::json::parse(input);
            reference = config.value("bootstrapSecretReference", reference);
        }
        if (!IsKeyForgeReference(reference)) {
            health.summary = "Bootstrap credential reference configuration is invalid.";
            return health;
        }
        const auto secret = ReadSecret(reference);
        if (secret && !secret->empty()) {
            health.status = "healthy";
            health.summary = "Protected bootstrap credential is readable; remote authorization has not been probed.";
        }
    } catch (...) {
        health.summary = "Protected credential readiness check failed.";
    }
    return health;
}
std::string KeyForgeModule::VaultPath() const {
    try {
        const auto configPath = LocalVaultConfigPath();
        const auto root = std::filesystem::weakly_canonical(configPath.parent_path().parent_path().parent_path());
        std::filesystem::path relative = "Content/.runtime/keyforge-v1.dpapi";
        if (std::ifstream input(configPath); input) {
            relative = nlohmann::json::parse(input).value("vaultPath", relative.generic_string());
        }
        if (relative.empty() || relative.is_absolute() || relative.has_root_name() || relative.has_root_directory()) return {};
        for (const auto& component : relative) {
            if (component == "..") return {};
        }
        const auto resolved = std::filesystem::weakly_canonical(root / relative);
        const auto confined = resolved.lexically_relative(root);
        if (confined.empty() || confined == "." || *confined.begin() == "..") return {};
        return resolved.string();
    } catch (...) {
        return {};
    }
}

bool KeyForgeModule::SaveOperatorSession(const std::string& session) {
    if (DesktopSessionDisabled()) return false;
    if (session.empty() || session.size() > 16384 || session.find('\0') != std::string::npos) return false;
#ifndef _WIN32
    return KeyForge::DesktopSession::Save(session);
#else
    const auto vault = VaultPath();
    if (vault.empty()) return false;
    std::error_code error;
    std::filesystem::create_directories(std::filesystem::path(vault).parent_path(), error);
    return !error && StoreSecret("keyforge://aegis/native-operator-session", session);
#endif
}

std::optional<std::string> KeyForgeModule::ReadOperatorSession() const {
    if (DesktopSessionDisabled()) return std::nullopt;
#ifdef _WIN32
    return ReadSecret("keyforge://aegis/native-operator-session");
#else
    return KeyForge::DesktopSession::Read();
#endif
}

void KeyForgeModule::ClearOperatorSession() {
    if (DesktopSessionDisabled()) return;
#ifdef _WIN32
    StoreSecret("keyforge://aegis/native-operator-session", "{}");
#else
    KeyForge::DesktopSession::Clear();
#endif
}

bool KeyForgeModule::StoreSecret(const std::string& reference, const std::string& value) {
#ifndef _WIN32
    (void)reference; (void)value; return false;
#else
    if (!IsKeyForgeReference(reference) || value.empty() || value.find('\0') != std::string::npos) return false;
    const auto vault = VaultPath();
    if (vault.empty()) return false;
    const ScopedVaultLock lock(vault);
    if (!lock.IsOwned()) return false;
    std::map<std::string, std::string> entries;
    if (std::ifstream input(vault, std::ios::binary); input) {
        char magic[8]{}; input.read(magic, sizeof(magic)); std::uint32_t count = 0;
        if (std::string(magic, sizeof(magic)) != "KFV1DPAP" || !ReadU32(input, count) || count > 4096) return false;
        for (std::uint32_t i = 0; i < count; ++i) { std::uint32_t keySize=0, valueSize=0; if (!ReadU32(input,keySize) || keySize>65536) return false; std::vector<unsigned char> key(keySize); if (!input.read(reinterpret_cast<char*>(key.data()),keySize) || !ReadU32(input,valueSize) || valueSize>1048576) return false; std::vector<unsigned char> secret(valueSize); if (!input.read(reinterpret_cast<char*>(secret.data()),valueSize)) return false; std::string decodedKey, decodedValue; if (!Unprotect(key,decodedKey)||!Unprotect(secret,decodedValue)) return false; entries.emplace(std::move(decodedKey),std::move(decodedValue)); }
    }
    entries[ReferenceKey(reference)] = value;
    const auto temporary = vault + ".tmp";
    std::ofstream output(temporary, std::ios::binary | std::ios::trunc); if (!output) return false;
    output.write("KFV1DPAP",8); WriteU32(output,static_cast<std::uint32_t>(entries.size()));
    for (const auto& entry : entries) { std::vector<unsigned char> key, secret; if (!Protect(entry.first,key)||!Protect(entry.second,secret)) return false; WriteU32(output,static_cast<std::uint32_t>(key.size())); output.write(reinterpret_cast<const char*>(key.data()),key.size()); WriteU32(output,static_cast<std::uint32_t>(secret.size())); output.write(reinterpret_cast<const char*>(secret.data()),secret.size()); }
    output.close(); if (!output) return false;
    return MoveFileExA(temporary.c_str(), vault.c_str(), MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH) != FALSE;
#endif
}

std::optional<std::string> KeyForgeModule::ReadSecret(const std::string& reference, SecretScope scope) const {
    if (!IsKeyForgeReference(reference)) return std::nullopt;
    // Block PKI material in generic .env, OAuth and bootstrap requests, including
    // flattened aliases that point to the same systemd credential file.
    if ((CredentialFileName(reference).rfind("pki-", 0) == 0) != (scope == SecretScope::Pki)) return std::nullopt;
#ifndef _WIN32
    const char* credentialDirectory = std::getenv("CREDENTIALS_DIRECTORY");
    if (!credentialDirectory || credentialDirectory[0] == '\0') return std::nullopt;
    // systemd credential names are flat identifiers; reference slashes were
    // normalized to dashes by CredentialFileName before encryption.
    const auto path = std::filesystem::path(credentialDirectory) / ("keyforge_" + CredentialFileName(reference));
    std::ifstream input(path, std::ios::binary);
    if (!input) return std::nullopt;
    std::string value((std::istreambuf_iterator<char>(input)), {});
    while (!value.empty() && (value.back() == '\n' || value.back() == '\r')) value.pop_back();
    return value.empty() || value.find('\0') != std::string::npos ? std::nullopt : std::optional<std::string>(std::move(value));
#else
    const auto vault = VaultPath();
    if (vault.empty()) return std::nullopt;
    const ScopedVaultLock lock(vault);
    if (!lock.IsOwned()) return std::nullopt;
    std::ifstream input(vault, std::ios::binary); char magic[8]{}; std::uint32_t count=0;
    if (!input.read(magic,8) || std::string(magic,8)!="KFV1DPAP" || !ReadU32(input,count) || count>4096) return std::nullopt;
    for (std::uint32_t i=0;i<count;++i) { std::uint32_t ks=0,vs=0; if(!ReadU32(input,ks)||ks>65536) return std::nullopt; std::vector<unsigned char> key(ks); if(!input.read(reinterpret_cast<char*>(key.data()),ks)||!ReadU32(input,vs)||vs>1048576) return std::nullopt; std::vector<unsigned char> value(vs); if(!input.read(reinterpret_cast<char*>(value.data()),vs)) return std::nullopt; std::string k,v; if(!Unprotect(key,k)||!Unprotect(value,v)) return std::nullopt; if(k==ReferenceKey(reference)) return v; }
    return std::nullopt;
#endif
}

bool KeyForgeModule::DispatchOAuthAuthenticatedRequest(const KeyForge::OAuthAuthenticatedRequest& request,
    std::function<void(KeyForge::OAuthAuthenticatedResponse)> onComplete) {
    const auto complete = [callback = std::move(onComplete)](KeyForge::OAuthAuthenticatedResponse response) {
        if (callback) callback(std::move(response));
    };
    if (!IsAllowedOAuthEndpoint(request.tokenEndpoint) ||
        !(IsAllowedOAuthEndpoint(request.resourceUrl) || Core::LocalAgentEndpointPolicy::Allows(request.resourceUrl)) || request.application.applicationId.empty() ||
        request.timeoutMs == 0 || request.timeoutMs > 30000 || request.maxResponseBytes == 0 || request.maxResponseBytes > 1048576) {
        complete({false, 0, {}, "rejected: invalid OAuth endpoints or application"}); return false;
    }
    const auto lease = EnsureOAuthApplication(request.application);
    const auto clientId = lease.accepted ? ReadSecret(lease.clientIdReference) : std::nullopt;
    const auto clientSecret = lease.accepted ? ReadSecret(lease.clientSecretReference) : std::nullopt;
    auto* http = dynamic_cast<Core::IHTTPAgent*>(Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("httpagent"));
    if (!clientId || !clientSecret || !http) { complete({false, 0, {}, "rejected: protected OAuth lease or HTTPAgent unavailable"}); return false; }
    const auto cache = OAuthTokens_;
    if (!cache) { complete({false, 0, {}, "rejected: OAuth broker is stopped"}); return false; }
    const auto cacheKey = nlohmann::json::array({request.tokenEndpoint, request.application.requestorExtensionId,
        request.application.applicationId, request.application.authorizationServerId, *clientId,
        request.application.scopes, request.application.audiences, request.application.accessTokenTtlSeconds}).dump();
    const auto granted = [http, request, cache, cacheKey, complete](KeyForge::OAuthAccessTokenCache::Result grant) mutable {
        if (grant.token.empty()) { complete({false, grant.status, {}, "rejected: OAuth token request failed"}); return; }
        Core::SecureHttpsRequest resource;
        resource.url = request.resourceUrl; resource.method = request.method; resource.body = request.body;
        resource.headers = request.headers; resource.headers["Authorization"] = "Bearer " + grant.token;
        resource.headers.emplace("Accept", "application/json"); resource.timeoutMs = request.timeoutMs; resource.maxResponseBytes = request.maxResponseBytes;
        auto completed = std::make_shared<std::atomic<bool>>(false);
        const auto resourceComplete = [cache, cacheKey, token = std::move(grant.token), complete, completed](Core::SecureHttpsResponse response) {
            if (completed->exchange(true)) return;
            // Revocation and permissions are still checked on every resource
            // request. Evict a rejected grant, never replay a GET or POST here.
            if (response.statusCode == 401 || response.statusCode == 403) cache->Invalidate(cacheKey, token);
            complete({response.transportSucceeded && response.statusCode >= 200 && response.statusCode < 300,
                response.statusCode, std::move(response.body), response.transportSucceeded ? "completed" : "transport failed"});
        };
        if (http->DispatchSecureHttpsAsync(resource, resourceComplete).empty()) resourceComplete({});
    };
    if (!cache->Acquire(cacheKey, granted)) return true;
    const auto encode = [](const std::string& value) { static constexpr char hex[] = "0123456789ABCDEF"; std::string out; for (const unsigned char c : value) { if (std::isalnum(c) || c == '-' || c == '_' || c == '.') out += static_cast<char>(c); else { out += '%'; out += hex[c >> 4]; out += hex[c & 15]; } } return out; };
    std::string scopes; for (const auto& scope : request.application.scopes) { if (!scopes.empty()) scopes += ' '; scopes += scope; }
    Core::SecureHttpsRequest token; token.url = request.tokenEndpoint; token.method = "POST";
    token.timeoutMs = request.timeoutMs;
    token.maxResponseBytes = std::min<std::size_t>(request.maxResponseBytes, 65536);
    token.body = "grant_type=client_credentials&client_id=" + encode(*clientId) + "&client_secret=" + encode(*clientSecret) + "&scope=" + encode(scopes);
    std::string audiences; for (const auto& audience : request.application.audiences) { if (!audiences.empty()) audiences += ' '; audiences += audience; }
    if (!audiences.empty()) token.body += "&audience=" + encode(audiences);
    token.headers.emplace("Content-Type", "application/x-www-form-urlencoded"); token.headers.emplace("Accept", "application/json");
    const auto grantStarted = KeyForge::OAuthAccessTokenCache::Clock::now();
    const auto dispatchId = http->DispatchSecureHttpsAsync(token, [cache, cacheKey, grantStarted, requestedTtl = request.application.accessTokenTtlSeconds](Core::SecureHttpsResponse tokenResponse) mutable {
        try {
            const auto parsed = nlohmann::json::parse(tokenResponse.body);
            const auto accessToken = parsed.value("access_token", "");
            if (!parsed.contains("expires_in") || !parsed["expires_in"].is_number_unsigned() || parsed["expires_in"].get<unsigned long long>() > 86400) {
                cache->Complete(cacheKey, {{}, tokenResponse.statusCode}, {}); return;
            }
            const auto lifetime = KeyForge::OAuthAccessTokenCache::Lifetime(parsed.value("expires_in", 0U), requestedTtl);
            if (!tokenResponse.transportSucceeded || tokenResponse.statusCode < 200 || tokenResponse.statusCode >= 300 ||
                parsed.value("token_type", "") != "Bearer" || accessToken.empty() || accessToken.size() > 16384 ||
                accessToken.find_first_of("\r\n") != std::string::npos || lifetime.count() == 0 || grantStarted + lifetime <= KeyForge::OAuthAccessTokenCache::Clock::now()) {
                cache->Complete(cacheKey, {{}, tokenResponse.statusCode}, {}); return;
            }
            cache->Complete(cacheKey, {accessToken, tokenResponse.statusCode}, grantStarted + lifetime);
        } catch (...) { cache->Complete(cacheKey, {{}, tokenResponse.statusCode}, {}); }
    });
    if (dispatchId.empty()) cache->Complete(cacheKey, {}, {});
    return !dispatchId.empty();
}

KeyForge::OAuthApplicationLease KeyForgeModule::EnsureOAuthApplication(
    const KeyForge::OAuthApplicationRequest& request) {
    KeyForge::OAuthApplicationLease lease;
    lease.applicationId = request.applicationId;
    if (!IsSafeIdentifier(request.requestorExtensionId) || !IsSafeIdentifier(request.applicationId) ||
        !IsSafeIdentifier(request.authorizationServerId) || request.scopes.empty() ||
        request.accessTokenTtlSeconds < 60 || request.accessTokenTtlSeconds > 3600) {
        lease.receipt = "rejected: invalid OAuth application request";
        NOVA_LOG("[KeyForge] Rejected invalid OAuth application request.", LogType::Warning);
        return lease;
    }
    if (!std::all_of(request.scopes.begin(), request.scopes.end(), IsSafeOAuthMetadata) ||
        !std::all_of(request.audiences.begin(), request.audiences.end(), IsSafeOAuthMetadata)) {
        lease.receipt = "rejected: invalid OAuth scope or audience";
        NOVA_LOG("[KeyForge] Rejected invalid OAuth scope or audience metadata.", LogType::Warning);
        return lease;
    }

    const auto leaseKey = request.authorizationServerId + ":" + request.applicationId;
    std::lock_guard<std::mutex> lock(OAuthLeaseMutex_);
    const auto existing = OAuthLeases_.find(leaseKey);
    if (existing != OAuthLeases_.end()) {
        return existing->second;
    }

    const auto referenceRoot = "keyforge://oauth/" + request.authorizationServerId + "/" + request.applicationId;
    lease.clientIdReference = referenceRoot + "/client-id";
    lease.clientSecretReference = referenceRoot + "/client-secret";
    // Existing vault material is sufficient and never leaves KeyForge.
    if (ReadSecret(lease.clientIdReference).has_value() && ReadSecret(lease.clientSecretReference).has_value()) {
        lease.accepted = true;
        lease.receipt = "accepted: existing OAuth application credential lease";
        OAuthLeases_.emplace(leaseKey, lease);
        return lease;
    }

#ifdef _WIN32
    // The bootstrap-protected Auth API endpoint is the primary provisioning
    // bridge. Its one-time secret response stays in memory, is DPAPI-protected
    // immediately, and never reaches a log or UI surface.
    const auto configPath = LocalVaultConfigPath();
    std::ifstream configFile(configPath); std::string config((std::istreambuf_iterator<char>(configFile)), {});
    std::string provisioningEndpoint = JsonString(config, "authApiProvisionEndpoint").value_or("");
    if (provisioningEndpoint.empty()) {
        const auto* localTestMode = std::getenv("CELESTIA_LOCAL_TEST_MODE");
        const auto* localBase = std::getenv("CELESTIA_AUTH_API_BASE_URL");
        if (localTestMode && std::string(localTestMode) == "1" && localBase && *localBase) {
            provisioningEndpoint = std::string(localBase) + "/api/v1/oauth/provision-application";
        }
    }
    const auto bootstrapReference = JsonString(config, "bootstrapSecretReference").value_or("keyforge://bootstrap/auth-api/provisioning");
    if (!provisioningEndpoint.empty() && IsKeyForgeReference(bootstrapReference)) {
        auto bootstrapSecret = ReadSecret(bootstrapReference);
        // Explicit local-test escape hatch: the provisioning key is supplied
        // only by the developer's process environment, used once, then moved
        // into the current-user DPAPI vault. Production never consults this.
        if (!bootstrapSecret) {
            const auto* localTestMode = std::getenv("CELESTIA_LOCAL_TEST_MODE");
            const auto* localBootstrap = std::getenv("CELESTIA_LOCAL_AUTH_API_PROVISIONING_KEY");
            if (localTestMode && std::string(localTestMode) == "1" && localBootstrap && *localBootstrap) {
                if (StoreSecret(bootstrapReference, localBootstrap)) bootstrapSecret = localBootstrap;
            }
        }
        if (bootstrapSecret) {
            const auto encode = [](const std::string& value) { return EncodeFormValue(value); };
            std::string body = "application_identity=" + encode(request.applicationId) +
                "&display_name=" + encode(request.applicationId) +
                "&access_token_ttl_seconds=" + std::to_string(request.accessTokenTtlSeconds);
            for (const auto& scope : request.scopes) body += "&scopes[]=" + encode(scope);
            for (const auto& audience : request.audiences) body += "&audiences[]=" + encode(audience);
            const auto payload = HttpPostForm(provisioningEndpoint, body, "X-KeyForge-Bootstrap: " + *bootstrapSecret + "\r\n");
            if (payload) {
                const auto clientId = OutputValue(*payload, "client_id");
                const auto clientSecret = OutputValue(*payload, "client_secret");
                if (clientId && clientSecret && StoreSecret(lease.clientIdReference, *clientId) &&
                    StoreSecret(lease.clientSecretReference, *clientSecret)) {
                    lease.accepted = true;
                    lease.receipt = "accepted: OAuth application credential provisioned";
                    OAuthLeases_.emplace(leaseKey, lease);
                    return lease;
                }
            }
        }
    }

    // Compatibility fallback for installations that do not expose the
    // bootstrap-protected endpoint yet. It is deliberately secondary; new
    // configurations should use authApiProvisionEndpoint above.
    const auto templateCommand = JsonString(config, "authApiRegisterCommand");
    if (templateCommand && !templateCommand->empty() && templateCommand->find('\r') == std::string::npos && templateCommand->find('\n') == std::string::npos) {
        std::string scopes;
        for (const auto& scope : request.scopes) { if (!scopes.empty()) scopes += " "; scopes += scope; }
        std::string command = *templateCommand;
        const auto replace = [&command](const std::string& needle, const std::string& value) { size_t p=0; while ((p=command.find(needle,p))!=std::string::npos) { command.replace(p,needle.size(),value); p+=value.size(); } };
        replace("{application}", request.applicationId); replace("{scopes}", scopes); replace("{ttl}", std::to_string(request.accessTokenTtlSeconds));
        FILE* pipe = _popen(command.c_str(), "r"); std::string output; char buffer[256];
        if (pipe) { while (fgets(buffer, sizeof(buffer), pipe)) output += buffer; const int status = _pclose(pipe); if (status == 0) { const auto clientId = OutputValue(output, "client_id"); const auto clientSecret = OutputValue(output, "client_secret"); if (clientId && clientSecret && StoreSecret(lease.clientIdReference,*clientId) && StoreSecret(lease.clientSecretReference,*clientSecret)) { lease.accepted=true; lease.receipt="accepted: OAuth application credential provisioned"; OAuthLeases_.emplace(leaseKey,lease); return lease; } } }
    }
#endif
    lease.receipt = "rejected: OAuth credentials are absent and no local KeyForge provisioning command succeeded";
    NOVA_LOG("[KeyForge] OAuth application provisioning failed without exposing credential material.", LogType::Warning);
    return lease;
}

KeyForge::DeviceAuthorizationResponse KeyForgeModule::BeginDeviceAuthorization(
    const KeyForge::DeviceAuthorizationRequest& request) {
    KeyForge::DeviceAuthorizationResponse response;
    if (!IsSafeIdentifier(request.requestorExtensionId) || !IsSafeIdentifier(request.applicationId) ||
        !IsSafeIdentifier(request.authorizationServerId) || request.scopes.empty() || request.audiences.empty() ||
        !std::all_of(request.scopes.begin(), request.scopes.end(), IsSafeOAuthMetadata) ||
        !std::all_of(request.audiences.begin(), request.audiences.end(), IsSafeOAuthMetadata)) {
        response.receipt = "rejected: invalid device authorization request";
        NOVA_LOG("[KeyForge] Rejected invalid device authorization request.", LogType::Warning);
        return response;
    }

    const auto lease = EnsureOAuthApplication({request.requestorExtensionId, request.applicationId,
                                               request.authorizationServerId, request.scopes, request.audiences, 600});
    if (!lease.accepted) {
        response.receipt = "rejected: OAuth application lease unavailable";
        return response;
    }
    const auto root = "keyforge://oauth/" + request.authorizationServerId + "/" + request.applicationId;
    const auto clientId = ReadSecret(root + "/client-id");
    const auto clientSecret = ReadSecret(root + "/client-secret");
#ifdef _WIN32
    const auto configPath = LocalVaultConfigPath();
    std::ifstream configFile(configPath); std::string config((std::istreambuf_iterator<char>(configFile)), {});
    std::string endpoint = JsonString(config, "deviceAuthorizationEndpoint").value_or("");
    if (endpoint.empty()) {
        const auto* localTestMode = std::getenv("CELESTIA_LOCAL_TEST_MODE");
        const auto* localBase = std::getenv("CELESTIA_AUTH_API_BASE_URL");
        if (localTestMode && std::string(localTestMode) == "1" && localBase && *localBase) {
            endpoint = std::string(localBase) + "/api/v1/oauth/device-authorize";
        }
    }
    if (clientId && clientSecret && !endpoint.empty()) {
        std::string scope;
        for (const auto& value : request.scopes) { if (!scope.empty()) scope += ' '; scope += value; }
        std::string audience;
        for (const auto& value : request.audiences) { if (!audience.empty()) audience += ' '; audience += value; }
        // Auth API credentials are sent exclusively in the TLS request body.
        const auto body = "client_id=" + EncodeFormValue(*clientId) +
            "&client_secret=" + EncodeFormValue(*clientSecret) +
            "&scope=" + EncodeFormValue(scope) + "&audience=" + EncodeFormValue(audience);
        const auto payload = HttpPostForm(endpoint, body, "");
        if (payload) {
            try {
                const auto data = nlohmann::json::parse(*payload);
                const auto uri = data.at("verification_uri").get<std::string>();
                const auto code = data.at("user_code").get<std::string>();
                const auto device = data.at("device_code").get<std::string>();
                if (!data.at("expires_in").is_number_integer() ||
                    (data.contains("interval") && !data.at("interval").is_number_integer())) {
                    response.receipt = "rejected: invalid device authorization timing";
                    return response;
                }
                const auto expires = data.at("expires_in").get<std::int64_t>();
                const auto interval = data.value("interval", std::int64_t{5});
                if (uri.empty() || uri.size() > 2048 || uri.find_first_of("\r\n") != std::string::npos ||
                    code.empty() || code.size() > 32 ||
                    device.empty() || device.size() > 256 || expires <= 0 || expires > 86400 ||
                    interval <= 0 || interval > expires) {
                    response.receipt = "rejected: invalid device authorization response";
                    return response;
                }
                response.accepted = true;
                response.verificationUri = uri;
                response.userCode = code;
                response.deviceCode = device;
                response.expiresInSeconds = static_cast<std::uint32_t>(expires);
                response.pollingIntervalSeconds = static_cast<std::uint32_t>(interval);
                response.receipt = "accepted: device authorization started";
                return response;
            } catch (...) {}
        }
    }
#endif
    response.receipt = "rejected: missing protected OAuth lease or secure device authorization endpoint";
    NOVA_LOG("[KeyForge] Device authorization rejected without exposing credential material.", LogType::Warning);
    return response;
}

KeyForge::DeviceTokenResponse KeyForgeModule::PollDeviceAuthorization(
    const KeyForge::DeviceTokenRequest& request) {
    KeyForge::DeviceTokenResponse response;
    if (!IsSafeIdentifier(request.requestorExtensionId) || !IsSafeIdentifier(request.applicationId) ||
        !IsSafeIdentifier(request.authorizationServerId) || request.deviceCode.empty() || request.deviceCode.size() > 256) {
        response.receipt = "rejected: invalid device token request";
        return response;
    }

    const auto root = "keyforge://oauth/" + request.authorizationServerId + "/" + request.applicationId;
    const auto clientId = ReadSecret(root + "/client-id");
    const auto clientSecret = ReadSecret(root + "/client-secret");
#ifdef _WIN32
    std::string endpoint;
    if (const auto* localTestMode = std::getenv("CELESTIA_LOCAL_TEST_MODE"); localTestMode && std::string(localTestMode) == "1") {
        if (const auto* localBase = std::getenv("CELESTIA_AUTH_API_BASE_URL"); localBase && *localBase) {
            endpoint = std::string(localBase) + "/api/v1/oauth/device-token";
        }
    }
    if (endpoint.empty()) {
        std::ifstream configFile(LocalVaultConfigPath());
        const std::string config((std::istreambuf_iterator<char>(configFile)), {});
        endpoint = JsonString(config, "deviceTokenEndpoint").value_or("");
    }
    if (clientId && clientSecret && !endpoint.empty()) {
        const auto body = "device_code=" + EncodeFormValue(request.deviceCode) +
            "&client_id=" + EncodeFormValue(*clientId) +
            "&client_secret=" + EncodeFormValue(*clientSecret);
        const auto payload = HttpPostForm(endpoint, body, "");
        if (payload) {
            try {
                const auto parsed = nlohmann::json::parse(*payload);
                const auto error = parsed.value("error", "");
                if (error == "authorization_pending") {
                    response.pending = true;
                    response.receipt = "pending: device authorization has not been approved";
                    return response;
                }
                const auto token = parsed.value("access_token", "");
                if (!token.empty()) {
                    response.accepted = true;
                    response.accessToken = token;
                    response.expiresInSeconds = parsed.value("expires_in", 0U);
                    response.authorityOrigin = endpoint.substr(0, endpoint.find('/', endpoint.find("://") + 3));
                    response.receipt = "accepted: device authorization completed";
                    return response;
                }
            } catch (...) {}
        }
    }
#endif
    response.receipt = "rejected: device-token exchange is unavailable or failed";
    return response;
}

KeyForge::RuntimeEnvironmentReceipt KeyForgeModule::MaterializeRemoteRuntimeEnvironment(
    const KeyForge::RuntimeEnvironmentRequest& request) {
    KeyForge::RuntimeEnvironmentReceipt receipt;
    receipt.targetId = request.targetId;
    receipt.remoteEnvironmentPath = request.remoteReleasePath + "/.runtime.env";
    if (!IsSafeIdentifier(request.requestorExtensionId) || !IsSafeIdentifier(request.targetId) ||
        !IsSafeReleasePath(request.remoteReleasePath) || request.secretReferences.empty() || request.remoteWriteMode != "0600") {
        receipt.receipt = "rejected: invalid runtime environment request";
        NOVA_LOG("[KeyForge] Rejected invalid runtime environment request.", LogType::Warning);
        return receipt;
    }
    for (const auto& entry : request.publicValues) {
        if (!IsSafeEnvironmentKey(entry.first) || !IsSingleLineText(entry.second)) {
            receipt.receipt = "rejected: invalid public environment value";
            NOVA_LOG("[KeyForge] Rejected invalid public environment metadata.", LogType::Warning);
            return receipt;
        }
    }
    for (const auto& entry : request.secretReferences) {
        if (!IsSafeEnvironmentKey(entry.first) || !IsKeyForgeReference(entry.second)) {
            receipt.receipt = "rejected: invalid secret reference";
            NOVA_LOG("[KeyForge] Rejected invalid runtime secret reference.", LogType::Warning);
            return receipt;
        }
    }

    std::string content;
    for (const auto& entry : request.publicValues) content += entry.first + "=" + entry.second + "\n";
    for (const auto& entry : request.secretReferences) {
        const auto secret = ReadSecret(entry.second);
        if (!secret || !IsSingleLineText(*secret)) {
            receipt.receipt = "rejected: referenced secret is absent or unsafe";
            NOVA_LOG("[KeyForge] Runtime environment materialization rejected; secret was not exposed.", LogType::Warning);
            return receipt;
        }
        content += entry.first + "=" + *secret + "\n";
    }
#ifndef _WIN32
    if (request.targetId == "local-service") {
        const auto destination = std::filesystem::path(request.remoteReleasePath) / ".env";
        receipt.remoteEnvironmentPath = destination.string();
        std::error_code error;
        std::filesystem::create_directories(destination.parent_path(), error);
        if (!error) {
            try {
                Core::PrivateDirectory::Write(destination, content);
                receipt.accepted = true;
                receipt.receipt = "accepted: protected local runtime environment written";
                return receipt;
            } catch (const std::exception&) {
                // A failed private write must never expose the payload in diagnostics.
            }
        }
        receipt.receipt = "rejected: protected local runtime environment write failed";
        return receipt;
    }
#endif
#ifdef _WIN32
    if (WriteRemoteEnvironment(request.targetId, receipt.remoteEnvironmentPath, content)) {
        receipt.accepted = true; receipt.receipt = "accepted: protected runtime environment written";
        NOVA_LOG("[KeyForge] Protected runtime environment written to verified remote target.", LogType::Log);
        return receipt;
    }
#endif
    receipt.receipt = "rejected: protected remote writer unavailable or remote verification failed";
    NOVA_LOG("[KeyForge] Runtime environment writer failed closed.", LogType::Warning);
    return receipt;
}

#ifdef KeyForge_EXPORTS
NOVA_DECLARE_MODULE_FACTORY(KEYFORGE_API, KeyForgeModule)
#endif
