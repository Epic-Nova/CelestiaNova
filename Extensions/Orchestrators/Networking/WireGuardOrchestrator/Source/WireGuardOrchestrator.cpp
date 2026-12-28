#include "WireGuardOrchestrator.h"

#include "Core/ProgressTracker.h"

#include <algorithm>
#include <charconv>
#include <cstdint>
#include <cstdlib>
#include <iostream>
#include <optional>
#include <set>
#include <utility>
#include <string_view>
#include <stdexcept>

#ifndef _WIN32
#include "Core/ExtensionRegistry.h"
#include "KeyForgeDeploymentContracts.h"
#include "TerminalAgent.h"

#include <cerrno>
#include <chrono>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <sstream>
#include <stdexcept>
#include <sys/stat.h>
#include <unistd.h>
#endif

namespace {
constexpr auto ExtensionId = "wireguardorchestrator";
constexpr auto Capabilities = {"wireguard.validate", "wireguard.preview", "wireguard.prepare", "wireguard.probe"};

std::string Environment(const char* key) {
    const auto* value = std::getenv(key);
    return value ? value : "";
}

bool IsLowercaseLetterOrDigit(char value) {
    return (value >= 'a' && value <= 'z') || (value >= '0' && value <= '9');
}

bool IsName(std::string_view value, std::size_t maximum, bool allowUnderscore) {
    return !value.empty() && value.size() <= maximum && IsLowercaseLetterOrDigit(value.front()) &&
        std::all_of(value.begin(), value.end(), [allowUnderscore](char character) {
            return IsLowercaseLetterOrDigit(character) || character == '-' || (allowUnderscore && character == '_');
        });
}

bool IsKeyForgeReference(std::string_view value) {
    constexpr std::string_view prefix = "keyforge://";
    if (value.substr(0, prefix.size()) != prefix || value.size() > 200) return false;
    value.remove_prefix(prefix.size());
    const auto alphanumeric = [](char character) {
        return IsLowercaseLetterOrDigit(character) || (character >= 'A' && character <= 'Z');
    };
    while (!value.empty()) {
        const auto end = value.find('/');
        const auto segment = value.substr(0, end);
        if (segment.empty() || !alphanumeric(segment.front()) ||
            !std::all_of(segment.begin(), segment.end(), [alphanumeric](char character) {
                return alphanumeric(character) || character == '.' || character == '-' || character == '_';
            })) return false;
        if (end == std::string_view::npos) return true;
        value.remove_prefix(end + 1);
    }
    return false;
}

bool IsWireGuardKey(std::string_view value) {
    constexpr std::string_view alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    if (value.size() != 44 || value.back() != '=' ||
        value.substr(0, 43).find_first_not_of(alphabet) != std::string_view::npos) return false;
    return alphabet.find(value[42]) % 4 == 0 && value.substr(0, 43).find_first_not_of('A') != std::string_view::npos;
}

std::optional<std::uint32_t> ParseUnsigned(std::string_view value, std::uint32_t maximum) {
    if (value.empty() || value.size() > 10 || (value.size() > 1 && value.front() == '0')) return {};
    std::uint32_t number = 0;
    const auto end = value.data() + value.size();
    const auto parsed = std::from_chars(value.data(), end, number);
    if (parsed.ec != std::errc{} || parsed.ptr != end || number > maximum) return {};
    return number;
}

std::optional<std::uint32_t> ParseIpv4(std::string_view address) {
    if (address.size() > 15) return {};
    std::uint32_t bits = 0;
    for (unsigned index = 0; index != 4; ++index) {
        const auto dot = address.find('.');
        if ((dot == std::string_view::npos) != (index == 3)) return {};
        const auto octet = ParseUnsigned(address.substr(0, dot), 255);
        if (!octet) return {};
        bits = (bits << 8) | *octet;
        if (index != 3) address.remove_prefix(dot + 1);
    }
    return bits;
}

bool IsPrivateIpv4(std::uint32_t address) {
    return (address >> 24) == 10 || (address >> 20) == 0xac1 || (address >> 16) == 0xc0a8;
}

struct Plan {
    std::string localCidr;
    std::string peerAddress;
    std::string peerKey;
    std::string keyReference;
    std::uint32_t listenPort = 0;
    std::string peerEndpoint;
    std::uint32_t keepalive = 0;
    std::vector<std::pair<std::string, std::string>> additionalPeers;
};

bool HasValidTunnelAddresses(const Plan& plan, std::string_view peerAddress) {
    const auto slash = plan.localCidr.find('/');
    if (slash == std::string::npos) return false;
    const auto local = ParseIpv4(std::string_view(plan.localCidr).substr(0, slash));
    const auto prefix = ParseUnsigned(std::string_view(plan.localCidr).substr(slash + 1), 31);
    const auto peer = ParseIpv4(peerAddress);
    if (!local || !peer || !prefix || *prefix < 24 || !IsPrivateIpv4(*local) || *local == *peer) return false;
    const auto mask = 0xffffffffu << (32 - *prefix);
    if ((*local & mask) != (*peer & mask)) return false;
    const auto hostBits = ~mask;
    return *prefix == 31 || ((*local & hostBits) != 0 && (*local & hostBits) != hostBits &&
        (*peer & hostBits) != 0 && (*peer & hostBits) != hostBits);
}

bool IsEndpoint(std::string_view endpoint) {
    const auto colon = endpoint.find(':');
    if (colon == std::string_view::npos) return false;
    const auto address = ParseIpv4(endpoint.substr(0, colon));
    const auto port = ParseUnsigned(endpoint.substr(colon + 1), 65535);
    return address && (*address >> 24) != 0 && (*address >> 24) != 127 && (*address >> 28) < 14 &&
        port && *port != 0;
}

std::optional<Plan> ReadPlan() {
    Plan plan;
    plan.localCidr = Environment("WIREGUARD_ADDRESS");
    plan.peerAddress = Environment("WIREGUARD_PEER_ADDRESS");
    plan.peerKey = Environment("WIREGUARD_PEER_PUBLIC_KEY");
    plan.keyReference = Environment("WIREGUARD_PRIVATE_KEY");
    plan.peerEndpoint = Environment("WIREGUARD_PEER_ENDPOINT");
    const auto port = ParseUnsigned(Environment("WIREGUARD_LISTEN_PORT"), 65535);
    const auto keepaliveText = Environment("WIREGUARD_KEEPALIVE_SECONDS");
    const auto keepalive = ParseUnsigned(keepaliveText.empty() ? "0" : keepaliveText, 65535);
    if (!HasValidTunnelAddresses(plan, plan.peerAddress) || !IsKeyForgeReference(plan.keyReference) ||
        !IsWireGuardKey(plan.peerKey) || !port || *port == 0 || !keepalive ||
        (!plan.peerEndpoint.empty() && !IsEndpoint(plan.peerEndpoint)) ||
        (plan.peerEndpoint.empty() && *keepalive != 0)) return {};
    const auto extra = Environment("WIREGUARD_ADDITIONAL_PEERS");
    if (extra.size() > 252 * 61 || (!extra.empty() && extra.back() == ',')) return {};
    std::set<std::string> addresses{plan.peerAddress}, keys{plan.peerKey};
    std::string_view remaining(extra);
    while (!remaining.empty()) {
        const auto end = remaining.find(',');
        const auto item = remaining.substr(0, end);
        const auto colon = item.find(':');
        if (colon == std::string_view::npos || plan.additionalPeers.size() >= 252) return {};
        const auto address = item.substr(0, colon);
        const auto key = item.substr(colon + 1);
        if (!HasValidTunnelAddresses(plan, address) || !IsWireGuardKey(key) ||
            !addresses.emplace(address).second || !keys.emplace(key).second) return {};
        plan.additionalPeers.emplace_back(address, key);
        if (end == std::string_view::npos) break;
        remaining.remove_prefix(end + 1);
    }
    plan.listenPort = *port;
    plan.keepalive = *keepalive;
    return plan;
}

std::string Render(const Plan& plan, std::string_view privateKey) {
    std::string output = "[Interface]\nAddress = " + plan.localCidr + "\nListenPort = " +
        std::to_string(plan.listenPort) + "\nTable = off\n";
    if (privateKey.empty()) {
        output += "# PrivateKey is supplied by KeyForge during preparation.\n";
    } else {
        output += "PrivateKey = ";
        output += privateKey;
        output += '\n';
    }
    output += "\n[Peer]\nPublicKey = " + plan.peerKey + "\nAllowedIPs = " + plan.peerAddress + "/32\n";
    if (!plan.peerEndpoint.empty()) output += "Endpoint = " + plan.peerEndpoint + '\n';
    if (plan.keepalive != 0) output += "PersistentKeepalive = " + std::to_string(plan.keepalive) + '\n';
    for (const auto& [address, key] : plan.additionalPeers) {
        output += "\n[Peer]\nPublicKey = " + key + "\nAllowedIPs = " + address + "/32\n";
    }
    return output;
}

void Report(const char* phase, bool failed = false) {
    Core::ProgressTracker::Publish({"wireguard", ExtensionId, phase, 100, false, failed});
}

#ifndef _WIN32
namespace fs = std::filesystem;

bool IsPrivate(const fs::path& path, mode_t type) {
    struct stat status {};
    return lstat(path.c_str(), &status) == 0 && (status.st_mode & S_IFMT) == type &&
        status.st_uid == geteuid() && (status.st_mode & 07777) == (type == S_IFDIR ? 0700 : 0600);
}

fs::path ProjectPath(const std::string& name) {
    const fs::path runtime = Environment("CELESTIA_RUNTIME_ROOT");
    if (!runtime.is_absolute()) throw std::runtime_error("Absolute runtime root required.");
    const auto root = fs::canonical(runtime);
    struct stat status {};
    if (lstat(root.c_str(), &status) != 0 || !S_ISDIR(status.st_mode) ||
        status.st_uid != geteuid() || (status.st_mode & (S_IWGRP | S_IWOTH)) != 0) {
        throw std::runtime_error("Unsafe runtime root.");
    }
    const auto profiles = root / "wireguard";
    const auto profile = profiles / name;
    for (const auto& directory : {profiles, profile}) {
        if ((mkdir(directory.c_str(), 0700) != 0 && errno != EEXIST) || !IsPrivate(directory, S_IFDIR)) {
            throw std::runtime_error("Unsafe WireGuard profile directory.");
        }
    }
    return profile;
}

class TemporaryConfig {
public:
    explicit TemporaryConfig(const fs::path& parent) : path_((parent / ".prepare-XXXXXX").string()) {
        if (!mkdtemp(path_.data())) throw std::runtime_error("Could not create private staging directory.");
    }
    TemporaryConfig(const TemporaryConfig&) = delete;
    TemporaryConfig& operator=(const TemporaryConfig&) = delete;
    ~TemporaryConfig() {
        std::error_code ignored;
        fs::remove(EnvironmentPath(), ignored);
        fs::remove(ConfigPath(), ignored);
        fs::remove(path_, ignored);
    }
    fs::path EnvironmentPath() const { return fs::path(path_) / ".env"; }
    fs::path ConfigPath() const { return fs::path(path_) / "wg0.conf"; }
    const std::string& Directory() const { return path_; }

private:
    std::string path_;
};

std::string ReadPrivateFile(const fs::path& path) {
    if (!IsPrivate(path, S_IFREG)) throw std::runtime_error("Unsafe WireGuard configuration file.");
    std::ifstream file(path, std::ios::binary);
    char bytes[32768];
    file.read(bytes, sizeof(bytes));
    if (!file.eof() || file.bad()) throw std::runtime_error("Could not read WireGuard configuration file.");
    return {bytes, static_cast<std::size_t>(file.gcount())};
}

bool Prepare(const Plan& plan, const std::string& name) {
    auto* broker = dynamic_cast<KeyForge::IDeploymentSecretBroker*>(
        Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("keyforge"));
    if (!broker) return false;
    const auto project = ProjectPath(name);
    const TemporaryConfig temporary(project);
    KeyForge::RuntimeEnvironmentRequest request;
    request.requestorExtensionId = ExtensionId;
    request.targetId = "local-service";
    request.remoteReleasePath = temporary.Directory();
    request.secretReferences["WIREGUARD_PRIVATE_KEY"] = plan.keyReference;
    if (!broker->MaterializeRemoteRuntimeEnvironment(request).accepted) return false;

    constexpr std::string_view prefix = "WIREGUARD_PRIVATE_KEY=";
    const auto record = ReadPrivateFile(temporary.EnvironmentPath());
    fs::remove(temporary.EnvironmentPath());
    if (record.size() != prefix.size() + 45 || record.back() != '\n' ||
        std::string_view(record).substr(0, prefix.size()) != prefix) return false;
    const auto key = std::string_view(record).substr(prefix.size(), 44);
    if (!IsWireGuardKey(key)) return false;

    const auto rendered = Render(plan, key);
    const auto staging = temporary.ConfigPath();
    std::ofstream output(staging, std::ios::binary);
    output << rendered;
    output.close();
    if (!output || chmod(staging.c_str(), 0600) != 0) return false;
    const auto destination = project / "wg0.conf";
    if (link(staging.c_str(), destination.c_str()) == 0) return true;
    return errno == EEXIST && ReadPrivateFile(destination) == rendered;
}

std::string QuoteShellPath(const fs::path& path) {
    std::string quoted = "'";
    for (const char character : path.string()) {
        if (character == '\r' || character == '\n') throw std::runtime_error("Invalid tunnel script path.");
        if (character == '\'') quoted += "'\\''";
        else quoted += character;
    }
    return quoted + "'";
}

std::string UtcNow() {
    const auto timestamp = std::chrono::system_clock::to_time_t(std::chrono::system_clock::now());
    std::tm utc{};
    gmtime_r(&timestamp, &utc);
    std::ostringstream text;
    text << std::put_time(&utc, "%Y-%m-%dT%H:%M:%SZ");
    return text.str();
}
#endif
} // namespace

std::vector<std::string> WireGuardOrchestratorModule::AdditionalPeerAddresses() const {
    const auto plan = ReadPlan();
    if (!plan) throw std::invalid_argument("Invalid WireGuard peer configuration.");
    std::vector<std::string> addresses;
    for (const auto& peer : plan->additionalPeers) addresses.push_back(peer.first);
    return addresses;
}

WireGuard::Tunnel WireGuardOrchestratorModule::TunnelFor(const std::string& profile, bool prepare) {
#ifndef _WIN32
    const auto plan = ReadPlan();
    if (!IsName(profile, 40, false) || !plan) throw std::invalid_argument("Invalid WireGuard profile or peer configuration.");
    if (prepare && !Prepare(*plan, profile)) throw std::runtime_error("Conflicting WireGuard profile or missing private key.");
    return {plan->localCidr.substr(0, plan->localCidr.find('/')), plan->peerAddress, plan->listenPort,
        prepare ? ProjectPath(profile).string() : std::string{}};
#else
    throw std::runtime_error("WireGuard hosting requires Linux.");
#endif
}

WireGuardOrchestratorModule::WireGuardOrchestratorModule() = default;
WireGuardOrchestratorModule::~WireGuardOrchestratorModule() = default;
void WireGuardOrchestratorModule::StartupModule() {}
void WireGuardOrchestratorModule::ShutdownModule() {}

std::vector<Core::FExtensionCliArgDescriptor> WireGuardOrchestratorModule::GetCliArgDescriptors() const {
    return {
        {"wireguard-validate", "Validate an explicit private WireGuard peer plan.", true},
        {"wireguard-preview", "Print a WireGuard plan with the private key omitted.", true},
        {"wireguard-prepare", "Write protected wg0.conf for a local container without starting its interface.", true},
        {"wireguard-probe", "Read local Linux WireGuard handshake readiness for an interface name.", true},
    };
}

void WireGuardOrchestratorModule::ApplyCliArgs(const std::vector<Core::FExtensionCliArg>& args) {
    for (const auto& arg : args) {
        if (arg.Flag == "wireguard-probe") {
            if (!IsName(arg.Value, 15, true) || arg.Value == "all" || arg.Value == "interfaces") {
                Report("Invalid local WireGuard interface name.", true);
            } else {
#ifdef _WIN32
                Report("WireGuard handshake probing requires Linux WireGuard tools.", true);
#else
                ProbeInterface(arg.Value);
#endif
            }
            continue;
        }
        if (!IsName(arg.Value, 40, false)) {
            Report("Invalid WireGuard deployment profile identifier.", true);
            continue;
        }
        const auto plan = ReadPlan();
        if (!plan) {
            Report("Invalid WireGuard address pair, peer key, endpoint, port, keepalive or KeyForge reference.", true);
            continue;
        }
        if (arg.Flag == "wireguard-preview") {
            std::cout << Render(*plan, {});
            Report("Redacted WireGuard configuration printed.");
        } else if (arg.Flag == "wireguard-validate") {
            Report("WireGuard profile is valid.");
        } else if (arg.Flag == "wireguard-prepare") {
#ifdef _WIN32
            Report("Local WireGuard KeyForge delivery requires Linux.", true);
#else
            try {
                if (Prepare(*plan, arg.Value)) {
                    Report("Protected WireGuard configuration prepared. No interface was started.");
                } else {
                    Report("Could not prepare WireGuard configuration. Check the credential and saved profile.", true);
                }
            } catch (const std::exception&) {
                Report("Could not prepare WireGuard configuration. Check the private runtime directory and saved profile.", true);
            }
#endif
        }
    }
}

#ifndef _WIN32
void WireGuardOrchestratorModule::ProbeInterface(const std::string& interface) {
    Core::NovaHealthSnapshot result{"unhealthy", "Local WireGuard status is unavailable.", UtcNow()};
    auto* terminal = dynamic_cast<CoreTerminal::ITerminalAgent*>(
        Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("terminalagent"));
    const auto descriptor = Core::ExtensionRegistry::Instance().GetExtensionDescriptorPath(ExtensionId);
    try {
        if (terminal && !descriptor.empty()) {
            const auto script = fs::path(descriptor).parent_path() / "Content" / "InfrastructureBoot" / "tunnel";
            CoreTerminal::TerminalCommandRequest request;
            request.command = "timeout -k 1s 5s /bin/sh " + QuoteShellPath(script) + " status " + interface;
            const auto probe = terminal->ExecuteCommandSync(request);
            if (probe.exitCode == 0 && probe.stdOut == "healthy\n") {
                result.status = "healthy";
                result.summary = "A local WireGuard peer completed a handshake in the past three minutes.";
            } else if (probe.stdOut == "degraded\n") {
                result.status = "degraded";
                result.summary = "No local WireGuard peer completed a handshake in the past three minutes.";
            }
        }
    } catch (const std::exception&) {
        // The result already describes the unavailable probe without platform details.
    }
    {
        std::lock_guard<std::mutex> guard(healthMutex_);
        health_ = result;
    }
    Report(result.summary.c_str(), result.status != "healthy");
}
#endif

Core::NovaCapabilityDescriptor WireGuardOrchestratorModule::GetCapabilityDescriptor() const {
    Core::NovaCapabilityDescriptor descriptor;
    descriptor.providerId = ExtensionId;
    descriptor.displayName = "WireGuard Orchestrator";
    descriptor.description = "Validates private peer configuration and measures local WireGuard handshake readiness.";
    descriptor.serviceCapabilities.assign(Capabilities.begin(), Capabilities.end());
    return descriptor;
}

Core::NovaHealthSnapshot WireGuardOrchestratorModule::GetHealthSnapshot() const {
    std::lock_guard<std::mutex> guard(healthMutex_);
    if (health_.updatedAtUtc.empty()) return {"unknown", "No local WireGuard interface has been probed.", {}};
    return health_;
}

NOVA_DECLARE_MODULE_FACTORY(NOVA_EXPORT, WireGuardOrchestratorModule)
