#include "RedisOrchestrator.h"

#include "Core/ProgressTracker.h"

#include <algorithm>
#include <charconv>
#include <cstdint>
#include <cstdlib>
#include <optional>
#include <string_view>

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
#include <fcntl.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

namespace {
constexpr auto ExtensionId = "redisorchestrator";

std::string Environment(const char* key) {
    const auto* value = std::getenv(key);
    return value ? value : "";
}

bool IsLowercaseLetterOrDigit(char character) {
    return (character >= 'a' && character <= 'z') || (character >= '0' && character <= '9');
}

bool IsLetterOrDigit(char character) {
    return IsLowercaseLetterOrDigit(character) || (character >= 'A' && character <= 'Z');
}

bool IsDeploymentId(std::string_view value) {
    return !value.empty() && value.size() <= 40 && IsLowercaseLetterOrDigit(value.front()) &&
        std::all_of(value.begin(), value.end(), [](char character) {
            return IsLowercaseLetterOrDigit(character) || character == '-';
        });
}

bool IsPasswordReference(std::string_view value) {
    constexpr std::string_view prefix = "keyforge://";
    if (value.substr(0, prefix.size()) != prefix || value.size() > 200) return false;
    value.remove_prefix(prefix.size());
    while (!value.empty()) {
        const auto end = value.find('/');
        const auto segment = value.substr(0, end);
        if (segment.empty() || !IsLetterOrDigit(segment.front()) ||
            !std::all_of(segment.begin(), segment.end(), [](char character) {
                return IsLetterOrDigit(character) ||
                    character == '.' || character == '_' || character == '-';
            })) return false;
        if (end == std::string_view::npos) return true;
        value.remove_prefix(end + 1);
    }
    return false;
}

struct RedisPlan {
    std::string passwordReference;
    std::string appendFsync;
    std::uint64_t maxMemoryBytes = 0;
};

std::optional<RedisPlan> ParsePlan(const std::string& reference, const std::string& fsync,
                                   std::string_view memory) {
    RedisPlan plan{reference, fsync, 0};
    if (!IsPasswordReference(reference) || (fsync != "always" && fsync != "everysec")) return {};
    const auto result = std::from_chars(memory.data(), memory.data() + memory.size(), plan.maxMemoryBytes);
    constexpr std::uint64_t GiB = 1024 * 1024 * 1024;
    if (result.ec != std::errc{} || result.ptr != memory.data() + memory.size() ||
        plan.maxMemoryBytes > 64 * GiB) return {};
    return plan;
}

std::optional<RedisPlan> ReadRequestedPlan() {
    const auto fsync = Environment("REDIS_APPEND_FSYNC");
    const auto memory = Environment("REDIS_MAX_MEMORY_BYTES");
    return ParsePlan(Environment("REDIS_PASSWORD"), fsync.empty() ? "everysec" : fsync,
                     memory.empty() ? "0" : memory);
}

void Report(const char* phase, int percent, bool active, bool failed = false) {
    Core::ProgressTracker::Publish({"redis", ExtensionId, phase, percent, active, failed});
}

#ifndef _WIN32
namespace fs = std::filesystem;
constexpr auto ProjectMarker = "celestia-redis/1";

bool IsPrivate(const fs::path& path, mode_t type) {
    struct stat status {};
    return lstat(path.c_str(), &status) == 0 && (status.st_mode & S_IFMT) == type &&
        status.st_uid == geteuid() && !(status.st_mode & (S_IRWXG | S_IRWXO));
}

void EnsurePrivateDirectory(const fs::path& path, bool create) {
    if (create && mkdir(path.c_str(), 0700) != 0 && errno != EEXIST) {
        throw std::runtime_error("Could not create Redis directory.");
    }
    if (!IsPrivate(path, S_IFDIR)) throw std::runtime_error("Unsafe Redis directory.");
}

fs::path ProjectPath(const std::string& id, bool create) {
    const fs::path runtime = Environment("CELESTIA_RUNTIME_ROOT");
    if (!runtime.is_absolute()) throw std::runtime_error("An absolute runtime root is required.");
    const auto root = fs::canonical(runtime);
    struct stat status {};
    if (lstat(root.c_str(), &status) != 0 || !S_ISDIR(status.st_mode) ||
        status.st_uid != geteuid() || (status.st_mode & (S_IWGRP | S_IWOTH)) != 0) {
        throw std::runtime_error("Unsafe Redis runtime root.");
    }
    const auto projects = root / "redis";
    const auto project = projects / id;
    EnsurePrivateDirectory(projects, create);
    EnsurePrivateDirectory(project, create);
    return project;
}

class ProjectLock {
public:
    explicit ProjectLock(const fs::path& project) {
        descriptor_ = open((project / ".lock").c_str(), O_RDWR | O_CREAT | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK, 0600);
        if (descriptor_ < 0) throw std::runtime_error("Could not open Redis deployment lock.");
        struct stat status {};
        if (fstat(descriptor_, &status) != 0 || !S_ISREG(status.st_mode) ||
            status.st_uid != geteuid() || status.st_nlink != 1 || flock(descriptor_, LOCK_EX | LOCK_NB) != 0) {
            close(descriptor_);
            throw std::runtime_error("Redis deployment lock is unavailable.");
        }
    }

    ProjectLock(const ProjectLock&) = delete;
    ProjectLock& operator=(const ProjectLock&) = delete;
    ~ProjectLock() { close(descriptor_); }

private:
    int descriptor_;
};

std::string ReadText(const fs::path& path) {
    if (!fs::is_regular_file(fs::symlink_status(path))) throw std::runtime_error("Invalid Redis deployment file.");
    std::ifstream input(path, std::ios::binary);
    char buffer[8192];
    input.read(buffer, sizeof(buffer));
    if (!input.eof() || input.bad()) throw std::runtime_error("Could not read Redis deployment file.");
    return {buffer, static_cast<std::size_t>(input.gcount())};
}

void EnsureFile(const fs::path& path, const std::string& content) {
    if (fs::exists(fs::symlink_status(path))) {
        if (ReadText(path) != content) throw std::runtime_error("Saved Redis deployment differs from plan.");
        return;
    }
    const auto pending = path.string() + ".pending";
    if (fs::exists(fs::symlink_status(pending))) fs::remove(pending);
    std::ofstream output(pending, std::ios::binary | std::ios::trunc);
    output << content;
    output.close();
    if (!output) throw std::runtime_error("Could not write Redis deployment file.");
    fs::rename(pending, path);
}

std::string PlanRecord(const RedisPlan& plan) {
    return std::string(ProjectMarker) + '\n' + plan.passwordReference + '\n' + plan.appendFsync +
        '\n' + std::to_string(plan.maxMemoryBytes) + '\n';
}

RedisPlan ReadSavedPlan(const fs::path& project) {
    const auto record = ReadText(project / ".managed");
    std::istringstream fields(record);
    std::string marker;
    std::string reference;
    std::string fsync;
    std::string memory;
    std::getline(fields, marker);
    std::getline(fields, reference);
    std::getline(fields, fsync);
    std::getline(fields, memory);
    const auto plan = ParsePlan(reference, fsync, memory);
    if (!plan || marker != ProjectMarker || record != PlanRecord(*plan)) {
        throw std::runtime_error("Invalid Redis deployment record.");
    }
    return *plan;
}

std::string BuildCompose(const RedisPlan& plan) {
    return
        "services:\n"
        "  redis:\n"
        "    image: redis:alpine@sha256:21090af93f8324db2f0f0f4f38a7c60369d47d917e000c3423d89d2ae2883537\n"
        "    restart: unless-stopped\n"
        "    entrypoint: [/bin/sh, /opt/celestia/redis-start.sh]\n"
        "    command: ['--appendfsync', '" + plan.appendFsync + "', '--maxmemory', '" +
            std::to_string(plan.maxMemoryBytes) + "', '--maxmemory-policy', 'noeviction']\n"
        "    environment:\n"
        "      REDIS_PASSWORD_FILE: /run/celestia/redis-password.env\n"
        "    tmpfs: [/tmp:mode=1777]\n"
        "    volumes:\n"
        "      - redis-data:/data\n"
        "      - type: bind\n"
        "        source: ./redis-start.sh\n"
        "        target: /opt/celestia/redis-start.sh\n"
        "        read_only: true\n"
        "        bind: { create_host_path: false }\n"
        "      - type: bind\n"
        "        source: ./secrets/.env\n"
        "        target: /run/celestia/redis-password.env\n"
        "        read_only: true\n"
        "        bind: { create_host_path: false }\n"
        "    healthcheck:\n"
        "      test: [CMD, /bin/sh, /opt/celestia/redis-start.sh, probe]\n"
        "      interval: 5s\n"
        "      timeout: 12s\n"
        "      retries: 5\n"
        "    networks: [private]\n"
        "volumes:\n"
        "  redis-data: {}\n"
        "networks:\n"
        "  private: { internal: true }\n";
}

bool MaterializePassword(const RedisPlan& plan, const fs::path& project) {
    const auto directory = project / "secrets";
    const auto destination = directory / ".env";
    EnsurePrivateDirectory(directory, true);
    if (fs::exists(fs::symlink_status(destination))) return IsPrivate(destination, S_IFREG);

    auto* broker = dynamic_cast<KeyForge::IDeploymentSecretBroker*>(
        Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("keyforge"));
    if (!broker) return false;
    const auto pending = directory / "pending";
    EnsurePrivateDirectory(pending, true);
    if (fs::exists(fs::symlink_status(pending / ".env"))) fs::remove(pending / ".env");
    KeyForge::RuntimeEnvironmentRequest request;
    request.requestorExtensionId = ExtensionId;
    request.targetId = "local-service";
    request.remoteReleasePath = pending.string();
    request.secretReferences["REDIS_PASSWORD"] = plan.passwordReference;
    if (!broker->MaterializeRemoteRuntimeEnvironment(request).accepted || !IsPrivate(pending / ".env", S_IFREG)) {
        return false;
    }
    fs::rename(pending / ".env", destination);
    return true;
}

void PrepareProject(const RedisPlan& plan, const fs::path& project) {
    const auto descriptor = Core::ExtensionRegistry::Instance().GetExtensionDescriptorPath(ExtensionId);
    if (descriptor.empty()) throw std::runtime_error("Missing Redis descriptor.");
    const auto asset = fs::path(descriptor).parent_path() / "Content" / "InfrastructureBoot" / "redis-start.sh";
    auto script = ReadText(asset);
    script.erase(std::remove(script.begin(), script.end(), '\r'), script.end());
    EnsureFile(project / ".managed", PlanRecord(plan));
    EnsureFile(project / "redis-start.sh", script);
    EnsureFile(project / "compose.yaml", BuildCompose(plan));
}

std::string QuoteShellPath(const fs::path& path) {
    std::string escaped = "'";
    for (const auto character : path.string()) {
        if (character == '\r' || character == '\n') throw std::runtime_error("Invalid Redis project path.");
        if (character == '\'') escaped += "'\\''";
        else escaped += character;
    }
    return escaped + "'";
}

bool RunCompose(const std::string& id, const fs::path& project, const char* command) {
    auto* terminal = dynamic_cast<CoreTerminal::ITerminalAgent*>(
        Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("terminalagent"));
    if (!terminal) return false;
    CoreTerminal::TerminalCommandRequest request;
    request.command = "cd " + QuoteShellPath(project) +
        " && timeout -k 5s 120s env -u DOCKER_HOST -u DOCKER_CONTEXT -u COMPOSE_PROFILES "
        "docker --context default compose --env-file /dev/null --project-name celestia-redis-" + id +
        " -f compose.yaml " + command;
    return terminal->ExecuteCommandSync(request).exitCode == 0;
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

RedisOrchestratorModule::RedisOrchestratorModule() = default;
RedisOrchestratorModule::~RedisOrchestratorModule() = default;
void RedisOrchestratorModule::StartupModule() {}
void RedisOrchestratorModule::ShutdownModule() {}

std::vector<Core::FExtensionCliArgDescriptor> RedisOrchestratorModule::GetCliArgDescriptors() const {
    return {
        {"redis-validate", "Validate Redis settings and the KeyForge reference without changing runtime state.", true},
        {"redis-apply", "Start a managed Redis deployment and wait for authenticated persistence readiness.", true},
        {"redis-probe", "Measure authenticated Redis readiness and AOF status.", true},
        {"redis-stop", "Stop a managed Redis deployment and retain its data volume.", true},
    };
}

void RedisOrchestratorModule::ApplyCliArgs(const std::vector<Core::FExtensionCliArg>& args) {
    for (const auto& arg : args) {
        const auto& id = arg.Value;
        if (!IsDeploymentId(id)) {
            Report("Invalid Redis deployment identifier.", 100, false, true);
            continue;
        }
        const bool apply = arg.Flag == "redis-apply";
        const bool validate = arg.Flag == "redis-validate";
        const auto plan = apply || validate ? ReadRequestedPlan() : std::optional<RedisPlan>{};
        if ((apply || validate) && !plan) {
            Report("Redis requires a KeyForge password reference, a valid AOF policy and a memory limit in bytes.", 100, false, true);
            continue;
        }
        if (validate) {
            Report("Redis deployment settings are valid.", 100, false);
            continue;
        }
#ifdef _WIN32
        Report("Managed Redis runtime and local KeyForge credentials require Linux.", 100, false, true);
#else
        const bool probe = arg.Flag == "redis-probe";
        try {
            const auto project = ProjectPath(id, apply);
            const ProjectLock lock(project);
            if (apply) {
                PrepareProject(*plan, project);
                Report("Materializing the protected Redis credential.", 25, true);
                if (!MaterializePassword(*plan, project)) {
                    Report("KeyForge Redis credential is unavailable.", 100, false, true);
                    continue;
                }
                Report("Starting Redis and checking AOF readiness.", 50, true);
                const bool ready = RunCompose(id, project, "up -d --wait --wait-timeout 45");
                SaveHealth(ready ? "healthy" : "unhealthy", ready ?
                    "Authenticated PING and AOF readiness passed." : "Redis failed to start or failed readiness.");
                Report(ready ? "Redis deployment is ready." : "Redis deployment failed readiness.", 100, false, !ready);
                continue;
            }

            const auto saved = ReadSavedPlan(project);
            if (ReadText(project / "compose.yaml") != BuildCompose(saved)) {
                throw std::runtime_error("Invalid Redis deployment configuration.");
            }
            if (probe) {
                const bool ready = RunCompose(id, project, "exec -T redis /bin/sh /opt/celestia/redis-start.sh probe");
                SaveHealth(ready ? "healthy" : "unhealthy", ready ?
                    "Authenticated PING and AOF readiness passed." : "Redis readiness check failed.");
                Report(ready ? "Redis readiness check passed." : "Redis readiness check failed.", 100, false, !ready);
            } else if (arg.Flag == "redis-stop") {
                const bool stopped = RunCompose(id, project, "stop");
                if (stopped) SaveHealth("unknown", "Managed Redis is stopped.");
                Report(stopped ? "Redis stopped. Its data volume is retained." : "Redis could not be stopped.", 100, false, !stopped);
            }
        } catch (const std::exception&) {
            if (probe) SaveHealth("unhealthy", "Managed Redis deployment could not be probed.");
            Report("Unable to use the managed Redis project. Check its runtime directory and saved plan.", 100, false, true);
        }
#endif
    }
}

Core::NovaCapabilityDescriptor RedisOrchestratorModule::GetCapabilityDescriptor() const {
    Core::NovaCapabilityDescriptor descriptor;
    descriptor.providerId = ExtensionId;
    descriptor.displayName = "Redis Orchestrator";
    descriptor.description = "Managed local Redis deployment with KeyForge authentication and AOF persistence.";
    descriptor.serviceCapabilities = {"redis.validate", "redis.apply", "redis.probe", "redis.stop"};
    return descriptor;
}

#ifndef _WIN32
void RedisOrchestratorModule::SaveHealth(const char* status, const char* summary) {
    std::lock_guard<std::mutex> guard(healthMutex_);
    health_ = {status, summary, UtcNow()};
}
#endif

Core::NovaHealthSnapshot RedisOrchestratorModule::GetHealthSnapshot() const {
    std::lock_guard<std::mutex> guard(healthMutex_);
    if (health_.updatedAtUtc.empty()) return {"unknown", "No managed Redis deployment has been probed.", {}};
    return health_;
}

NOVA_DECLARE_MODULE_FACTORY(NOVA_EXPORT, RedisOrchestratorModule)
