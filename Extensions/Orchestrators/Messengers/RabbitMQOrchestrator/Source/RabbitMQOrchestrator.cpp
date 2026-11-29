#include "RabbitMQOrchestrator.h"

#include "RabbitMQPlan.h"
#include "Core/ExtensionRegistry.h"
#include "Core/ProgressTracker.h"
#include "KeyForgeDeploymentContracts.h"
#include "TerminalAgent.h"

#include <chrono>
#include <cstdlib>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <sstream>
#include <stdexcept>
#include <utility>

namespace {
namespace fs = std::filesystem;
constexpr auto ExtensionId = "rabbitmqorchestrator";
constexpr auto ProjectMarker = "celestia-rabbitmq/1\n";

std::string Environment(const char* name) {
    const auto* value = std::getenv(name);
    return value ? value : "";
}

RabbitMQ::Plan ReadPlan(const std::string& deployment) {
    RabbitMQ::Plan plan;
    plan.deployment = deployment;
    auto vhost = Environment("RABBITMQ_VHOST");
    if (!vhost.empty()) plan.vhost = std::move(vhost);
    plan.publicPrincipal = {Environment("RABBITMQ_USER"), Environment("RABBITMQ_PASSWORD")};
    const auto recipients = Environment("RABBITMQ_PUBLIC_SHARDS");
    if (!recipients.empty()) {
        std::size_t start = 0;
        while (plan.publicShards.size() <= 32) {
            const auto comma = recipients.find(',', start);
            plan.publicShards.push_back(recipients.substr(start, comma - start));
            if (comma == std::string::npos) break;
            start = comma + 1;
        }
    }
    RabbitMQ::PrivateRoute route{
        Environment("RABBITMQ_PRIVATE_SHARD"), Environment("RABBITMQ_PRIVATE_QUEUE"),
        Environment("RABBITMQ_PRIVATE_ROUTING_KEY"),
        {Environment("RABBITMQ_PRIVATE_USER"), Environment("RABBITMQ_PRIVATE_PASSWORD")}
    };
    if (!route.shard.empty() || !route.queue.empty() || !route.routingKey.empty() ||
        !route.principal.user.empty() || !route.principal.passwordReference.empty()) {
        plan.privateRoute = std::move(route);
    }
    return plan;
}

std::string ReadText(const fs::path& path) {
    if (!fs::is_regular_file(fs::symlink_status(path)) || fs::file_size(path) > 32768) {
        throw std::runtime_error("Invalid deployment file.");
    }
    std::ifstream input(path, std::ios::binary);
    if (!input) throw std::runtime_error("Could not open deployment file.");
    std::string text;
    std::string line;
    while (std::getline(input, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        text += line + '\n';
    }
    if (!input.eof()) throw std::runtime_error("Could not read deployment file.");
    return text;
}

#ifndef _WIN32
void EnsureFile(const fs::path& path, const std::string& content) {
    if (fs::exists(fs::symlink_status(path))) {
        if (ReadText(path) != content) throw std::runtime_error("Managed deployment differs from its saved plan.");
        return;
    }
    auto pending = path;
    pending += ".pending";
    if (fs::is_symlink(fs::symlink_status(pending))) throw std::runtime_error("Unsafe deployment file.");
    std::ofstream output(pending, std::ios::binary | std::ios::trunc);
    output << content;
    output.close();
    if (!output) throw std::runtime_error("Could not write deployment file.");
    fs::rename(pending, path);
}
#endif

fs::path ProjectPath(const std::string& id) {
    const fs::path runtime = Environment("CELESTIA_RUNTIME_ROOT");
    if (!runtime.is_absolute() || !fs::is_directory(runtime)) {
        throw std::runtime_error("An existing absolute CELESTIA_RUNTIME_ROOT is required.");
    }
    const auto projects = fs::canonical(runtime) / "rabbitmq";
    const auto project = projects / id;
    if (fs::is_symlink(fs::symlink_status(projects)) || fs::is_symlink(fs::symlink_status(project))) {
        throw std::runtime_error("RabbitMQ deployment directory cannot be a symbolic link.");
    }
    return project;
}

class ProjectLock {
public:
    explicit ProjectLock(const fs::path& project) : path_(project / ".operation-lock") {
        if (!fs::create_directory(path_)) throw std::runtime_error("RabbitMQ deployment is already being changed.");
    }
    ~ProjectLock() {
        std::error_code ignored;
        fs::remove(path_, ignored);
    }
    ProjectLock(const ProjectLock&) = delete;
    ProjectLock& operator=(const ProjectLock&) = delete;
private:
    fs::path path_;
};

bool RunCompose(const RabbitMQ::Plan& plan, const fs::path& project, const char* command) {
    auto* terminal = dynamic_cast<CoreTerminal::ITerminalAgent*>(
        Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("terminalagent"));
    if (!terminal) return false;
    CoreTerminal::TerminalCommandRequest request;
    request.workingDirectory = project.string();
    request.command = "docker --context default compose --project-name celestia-rabbitmq-" + plan.deployment +
        " -f compose.yaml " + command;
    return terminal->ExecuteCommandSync(request).exitCode == 0;
}

void Report(const std::string& phase, int percent, bool active, bool failed = false) {
    Core::ProgressTracker::Publish({"rabbitmq", ExtensionId, phase, percent, active, failed});
}

#ifndef _WIN32
void PrepareProject(const fs::path& project) {
    fs::create_directories(project.parent_path());
    if (fs::create_directory(project)) {
        fs::permissions(project, fs::perms::owner_all, fs::perm_options::replace);
        EnsureFile(project / ".managed", ProjectMarker);
    }
    if (ReadText(project / ".managed") != ProjectMarker) throw std::runtime_error("Invalid local project.");
}

bool MaterializeCredentials(const RabbitMQ::Plan& plan, const fs::path& project) {
    const auto directory = project / "secrets";
    const auto environment = directory / ".env";
    if (fs::is_symlink(fs::symlink_status(directory))) return false;
    fs::create_directory(directory);
    fs::permissions(directory, fs::perms::owner_all, fs::perm_options::replace);
    KeyForge::RuntimeEnvironmentRequest request;
    request.requestorExtensionId = ExtensionId;
    request.targetId = "local-service";
    request.remoteReleasePath = directory.string();
    request.secretReferences["RABBITMQ_PASSWORD"] = plan.publicPrincipal.passwordReference;
    std::string references = "RABBITMQ_PASSWORD=" + plan.publicPrincipal.passwordReference + '\n';
    if (plan.privateRoute) {
        request.secretReferences["RABBITMQ_PRIVATE_PASSWORD"] = plan.privateRoute->principal.passwordReference;
        references += "RABBITMQ_PRIVATE_PASSWORD=" + plan.privateRoute->principal.passwordReference + '\n';
    }
    EnsureFile(directory / "references", references);
    if (fs::is_regular_file(fs::symlink_status(environment))) return true;
    if (fs::exists(fs::symlink_status(environment))) return false;
    auto* keyforge = dynamic_cast<KeyForge::IDeploymentSecretBroker*>(
        Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("keyforge"));
    if (!keyforge) return false;
    const auto receipt = keyforge->MaterializeRemoteRuntimeEnvironment(request);
    return receipt.accepted && fs::is_regular_file(fs::symlink_status(environment));
}

bool PrepareTopology(const RabbitMQ::Plan& plan, const fs::path& project) {
    const auto descriptor = Core::ExtensionRegistry::Instance().GetExtensionDescriptorPath(ExtensionId);
    if (descriptor.empty()) return false;
    const auto content = fs::path(descriptor).parent_path() / "Content";
    EnsureFile(project / "compose.yaml", RabbitMQ::BuildCompose(plan));
    EnsureFile(project / "definitions.template.json", RabbitMQ::BuildDefinitionsTemplate(plan));
    EnsureFile(project / "start-rabbitmq.sh", ReadText(content / "start-rabbitmq.sh"));
    const auto config = project / "rabbitmq.conf";
    EnsureFile(config, ReadText(content / "rabbitmq.conf"));
    // The image drops to the rabbitmq user before loading this non-secret file.
    fs::permissions(config, fs::perms::owner_read | fs::perms::owner_write |
        fs::perms::group_read | fs::perms::others_read, fs::perm_options::replace);
    return true;
}
#endif

std::string UtcNow() {
    const auto timestamp = std::chrono::system_clock::to_time_t(std::chrono::system_clock::now());
    std::tm utc{};
#ifdef _WIN32
    gmtime_s(&utc, &timestamp);
#else
    gmtime_r(&timestamp, &utc);
#endif
    std::ostringstream text;
    text << std::put_time(&utc, "%Y-%m-%dT%H:%M:%SZ");
    return text.str();
}
} // namespace

RabbitMQOrchestratorModule::RabbitMQOrchestratorModule() = default;
RabbitMQOrchestratorModule::~RabbitMQOrchestratorModule() = default;
void RabbitMQOrchestratorModule::StartupModule() {}
void RabbitMQOrchestratorModule::ShutdownModule() {}

std::vector<Core::FExtensionCliArgDescriptor> RabbitMQOrchestratorModule::GetCliArgDescriptors() const {
    return {
        {"rabbitmq-validate", "Validate a local RabbitMQ deployment plan without changing its state.", true},
        {"rabbitmq-apply", "Start a validated local RabbitMQ deployment and wait for broker readiness.", true},
        {"rabbitmq-probe", "Check readiness and broker alarms for a managed deployment.", true},
        {"rabbitmq-stop", "Stop a managed RabbitMQ deployment while keeping its data volume.", true},
    };
}

void RabbitMQOrchestratorModule::ApplyCliArgs(const std::vector<Core::FExtensionCliArg>& args) {
    std::lock_guard<std::mutex> guard(operationMutex_);
    for (const auto& arg : args) {
        RabbitMQ::Plan plan;
        plan.deployment = arg.Value;
        if (!RabbitMQ::IsDeploymentId(plan.deployment)) {
            Report("Invalid RabbitMQ deployment identifier.", 100, false, true);
            continue;
        }
        const bool apply = arg.Flag == "rabbitmq-apply";
        if (apply || arg.Flag == "rabbitmq-validate") {
            plan = ReadPlan(arg.Value);
            std::string error;
            if (!RabbitMQ::NormalizePlan(plan, error)) {
                Report(error, 100, false, true);
                continue;
            }
            if (!apply) {
                Report("RabbitMQ plan is valid.", 100, false);
                continue;
            }
        }
        try {
            const auto project = ProjectPath(plan.deployment);
            if (apply) {
#ifdef _WIN32
                Report("KeyForge local credential materialization requires Linux.", 100, false, true);
#else
                PrepareProject(project);
                const ProjectLock lock(project);
                if (!PrepareTopology(plan, project)) throw std::runtime_error("Missing packaged broker configuration.");
                Report("Preparing protected broker configuration.", 25, true);
                if (!MaterializeCredentials(plan, project)) {
                    Report("KeyForge broker credentials are unavailable.", 100, false, true);
                    continue;
                }
                if (!RunCompose(plan, project, "config --quiet")) {
                    Report("RabbitMQ deployment configuration was rejected.", 100, false, true);
                    continue;
                }
                Report("Starting RabbitMQ and waiting for readiness.", 50, true);
                const bool ok = RunCompose(plan, project, "up -d --wait --wait-timeout 90");
                SaveHealth(ok ? "healthy" : "unhealthy", ok ? "Broker is running without local alarms." : "Broker failed readiness checks.");
                Report(ok ? "RabbitMQ deployment is ready." : "RabbitMQ deployment failed readiness checks.", 100, false, !ok);
#endif
                continue;
            }

            if (ReadText(project / ".managed") != ProjectMarker ||
                ReadText(project / "compose.yaml") != RabbitMQ::BuildCompose(plan)) {
                throw std::runtime_error("Invalid local project.");
            }
            if (arg.Flag == "rabbitmq-probe") {
                const bool ok = RunCompose(plan, project, "exec -T rabbitmq rabbitmq-diagnostics -q check_running") &&
                    RunCompose(plan, project, "exec -T rabbitmq rabbitmq-diagnostics -q check_local_alarms");
                SaveHealth(ok ? "healthy" : "unhealthy", ok ? "Broker is running without local alarms." : "Broker readiness check failed.");
                Report(ok ? "RabbitMQ readiness check passed." : "RabbitMQ readiness check failed.", 100, false, !ok);
            } else if (arg.Flag == "rabbitmq-stop") {
                const ProjectLock lock(project);
                const bool stopped = RunCompose(plan, project, "stop");
                if (stopped) SaveHealth("unknown", "Managed broker is stopped.");
                Report(stopped ? "RabbitMQ stopped. Its volume is retained." : "RabbitMQ could not be stopped.", 100, false, !stopped);
            }
        } catch (...) {
            Report("Unable to use the managed RabbitMQ project. Check its saved plan and runtime directory.", 100, false, true);
        }
    }
}

Core::NovaCapabilityDescriptor RabbitMQOrchestratorModule::GetCapabilityDescriptor() const {
    Core::NovaCapabilityDescriptor descriptor;
    descriptor.providerId = ExtensionId;
    descriptor.displayName = "RabbitMQ Orchestrator";
    descriptor.description = "Managed local RabbitMQ topology, runtime and readiness.";
    descriptor.serviceCapabilities = {"rabbitmq.validate", "rabbitmq.apply", "rabbitmq.probe", "rabbitmq.stop"};
    return descriptor;
}

void RabbitMQOrchestratorModule::SaveHealth(const char* status, const char* summary) {
    std::lock_guard<std::mutex> guard(healthMutex_);
    health_ = {status, summary, UtcNow()};
}

Core::NovaHealthSnapshot RabbitMQOrchestratorModule::GetHealthSnapshot() const {
    std::lock_guard<std::mutex> guard(healthMutex_);
    return health_;
}
