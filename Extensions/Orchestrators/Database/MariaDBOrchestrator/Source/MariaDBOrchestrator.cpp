#include "MariaDBOrchestrator.h"

#include "MariaDBPlan.h"
#include "Core/ExtensionRegistry.h"
#include "Core/ProgressTracker.h"
#include "KeyForgeDeploymentContracts.h"
#include "TerminalAgent.h"

#include <chrono>
#include <cstdint>
#include <cstdlib>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <random>
#include <sstream>
#include <stdexcept>

#ifndef _WIN32
#include <fcntl.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

namespace {
constexpr auto ExtensionId = "mariadborchestrator";

std::string Environment(const char* name) {
    const auto* value = std::getenv(name);
    return value ? value : "";
}

MariaDB::Plan ReadPlan(const std::string& id) {
    MariaDB::Plan plan;
    plan.deploymentId = id;
    plan.applicationUser = Environment("MARIADB_USER");
    plan.rootPasswordReference = Environment("MARIADB_ROOT_PASSWORD");
    plan.applicationPasswordReference = Environment("MARIADB_PASSWORD");
    if (auto schema = Environment("DB_DATABASE"); !schema.empty()) {
        plan.applicationSchema = schema;
    }
    if (auto schema = Environment("AUTH_DB_DATABASE"); !schema.empty()) {
        plan.authSchema = schema;
    }
    if (auto schema = Environment("RESTRICTIONS_DB_DATABASE"); !schema.empty()) {
        plan.restrictionsSchema = schema;
    }
    return plan;
}

void Report(const std::string& phase, int percent, bool active, bool failed = false) {
    Core::ProgressTracker::Publish({"mariadb", ExtensionId, phase, percent, active, failed});
}

#ifndef _WIN32
namespace fs = std::filesystem;

class DeploymentError : public std::runtime_error {
public:
    using std::runtime_error::runtime_error;
};

void RequireDirectory(const fs::path& path, mode_t forbiddenPermissions) {
    struct stat attributes {};
    if (lstat(path.c_str(), &attributes) != 0 || !S_ISDIR(attributes.st_mode) ||
        attributes.st_uid != geteuid() || (attributes.st_mode & forbiddenPermissions) != 0) {
        throw DeploymentError("MariaDB requires a private, operator-owned runtime directory.");
    }
}

void CreatePrivateDirectory(const fs::path& path) {
    if (mkdir(path.c_str(), 0700) != 0 && !fs::is_directory(fs::symlink_status(path))) {
        throw DeploymentError("Could not create the managed MariaDB deployment directory.");
    }
    RequireDirectory(path, 0077);
}

fs::path ProjectPath(const std::string& id, bool apply) {
    const fs::path runtime = Environment("CELESTIA_RUNTIME_ROOT");
    if (!runtime.is_absolute()) {
        throw DeploymentError("MariaDB requires an existing absolute CELESTIA_RUNTIME_ROOT.");
    }
    RequireDirectory(runtime, 0022);
    const auto projects = fs::canonical(runtime) / "mariadb";
    const auto project = projects / id;
    if (apply) {
        CreatePrivateDirectory(projects);
        CreatePrivateDirectory(project);
    } else {
        RequireDirectory(projects, 0077);
        RequireDirectory(project, 0077);
    }
    return project;
}

class ProjectLock {
public:
    explicit ProjectLock(const fs::path& project) {
        fd_ = open((project / ".operation-lock").c_str(), O_CREAT | O_NOFOLLOW | O_CLOEXEC | O_RDWR, 0600);
        struct stat attributes {};
        if (fd_ < 0 || fstat(fd_, &attributes) != 0 || !S_ISREG(attributes.st_mode) ||
            attributes.st_uid != geteuid() || attributes.st_nlink != 1 || (attributes.st_mode & 0077) != 0 ||
            flock(fd_, LOCK_EX | LOCK_NB) != 0) {
            if (fd_ >= 0) {
                close(fd_);
            }
            throw DeploymentError("Could not lock the managed MariaDB deployment.");
        }
    }
    ~ProjectLock() {
        close(fd_);
    }
    ProjectLock(const ProjectLock&) = delete;
    ProjectLock& operator=(const ProjectLock&) = delete;

private:
    int fd_ = -1;
};

std::string ReadText(const fs::path& path, bool normalizeLineEndings = false) {
    if (!fs::is_regular_file(fs::symlink_status(path)) || fs::file_size(path) > 16384) {
        throw DeploymentError("MariaDB deployment file is absent or invalid.");
    }
    std::ifstream input(path, std::ios::binary);
    if (!input) {
        throw DeploymentError("Could not open MariaDB deployment file.");
    }
    std::string contents;
    std::string line;
    while (std::getline(input, line)) {
        if (normalizeLineEndings && !line.empty() && line.back() == '\r') {
            line.pop_back();
        }
        contents += line;
        if (!input.eof()) {
            contents += '\n';
        }
    }
    if (!input.eof() || input.bad()) {
        throw DeploymentError("Could not read MariaDB deployment file.");
    }
    return contents;
}

void EnsureFile(const fs::path& path, const std::string& contents, bool apply) {
    if (!apply || fs::exists(fs::symlink_status(path))) {
        if (ReadText(path) != contents) {
            throw DeploymentError("MariaDB deployment file differs from its packaged configuration.");
        }
        return;
    }
    auto staging = path;
    staging += ".pending";
    const auto status = fs::symlink_status(staging);
    if (fs::exists(status) && !fs::is_regular_file(status)) {
        throw DeploymentError("Invalid MariaDB deployment staging file.");
    }
    std::ofstream output(staging, std::ios::binary | std::ios::trunc);
    output << contents;
    output.close();
    if (!output || chmod(staging.c_str(), 0644) != 0) {
        throw DeploymentError("Could not install MariaDB deployment file.");
    }
    fs::rename(staging, path);
}

std::string ProjectPrefix(const std::string& id) {
    return "celestia-mariadb-" + id + "-";
}

std::string CreateProjectName(const std::string& id) {
    std::random_device random;
    std::ostringstream name;
    name << ProjectPrefix(id) << std::hex << std::setfill('0')
        << std::setw(8) << static_cast<std::uint32_t>(random())
        << std::setw(8) << static_cast<std::uint32_t>(random());
    return name.str();
}

std::string SavePlan(const MariaDB::Plan& plan, const std::string& projectName) {
    return "celestia-mariadb/1\n" + projectName + '\n' + plan.applicationUser + '\n' +
        plan.applicationSchema + '\n' + plan.authSchema + '\n' + plan.restrictionsSchema + '\n' +
        plan.rootPasswordReference + '\n' + plan.applicationPasswordReference + '\n';
}

struct ProjectState {
    MariaDB::Plan plan;
    std::string name;
};

ProjectState LoadProject(const fs::path& project, const MariaDB::Plan& requested, bool apply) {
    const auto manifest = project / ".managed";
    if (apply && !fs::exists(fs::symlink_status(manifest))) {
        EnsureFile(manifest, SavePlan(requested, CreateProjectName(requested.deploymentId)), true);
    }
    const auto stored = ReadText(manifest);
    std::istringstream input(stored);
    ProjectState state;
    state.plan.deploymentId = requested.deploymentId;
    std::string version;
    std::getline(input, version);
    std::getline(input, state.name);
    std::getline(input, state.plan.applicationUser);
    std::getline(input, state.plan.applicationSchema);
    std::getline(input, state.plan.authSchema);
    std::getline(input, state.plan.restrictionsSchema);
    std::getline(input, state.plan.rootPasswordReference);
    std::getline(input, state.plan.applicationPasswordReference);

    const auto prefix = ProjectPrefix(state.plan.deploymentId);
    const auto suffix = state.name.size() == prefix.size() + 16 ? state.name.substr(prefix.size()) : "";
    if (version != "celestia-mariadb/1" || !MariaDB::Validate(state.plan).empty() ||
        state.name.compare(0, prefix.size(), prefix) != 0 || suffix.empty() ||
        suffix.find_first_not_of("0123456789abcdef") != std::string::npos ||
        SavePlan(state.plan, state.name) != stored) {
        throw DeploymentError("Saved MariaDB deployment is invalid.");
    }
    if (apply && SavePlan(requested, state.name) != stored) {
        throw DeploymentError("Requested MariaDB plan differs from the saved deployment.");
    }
    return state;
}

bool IsProtectedEnvironment(const fs::path& path) {
    struct stat attributes {};
    return lstat(path.c_str(), &attributes) == 0 && S_ISREG(attributes.st_mode) &&
        (attributes.st_mode & 0777) == 0600 && attributes.st_uid == geteuid() &&
        attributes.st_size > 0 && attributes.st_size <= 4096 && attributes.st_nlink == 1;
}

void RequireCredentials(const fs::path& project, const MariaDB::Plan& plan, bool apply) {
    const auto secrets = project / "secrets";
    const auto environment = secrets / ".env";
    if (apply) {
        CreatePrivateDirectory(secrets);
    } else {
        RequireDirectory(secrets, 0077);
    }
    if (IsProtectedEnvironment(environment)) {
        return;
    }
    if (!apply || fs::exists(fs::symlink_status(environment))) {
        throw DeploymentError("MariaDB credentials file is absent or its permissions are unsafe.");
    }

    const auto staging = secrets / "staging";
    const auto pending = staging / ".env";
    CreatePrivateDirectory(staging);
    if (fs::exists(fs::symlink_status(pending))) {
        struct stat attributes {};
        if (lstat(pending.c_str(), &attributes) != 0 || !S_ISREG(attributes.st_mode) ||
            attributes.st_uid != geteuid() || attributes.st_nlink != 1) {
            throw DeploymentError("MariaDB credentials staging file is unsafe.");
        }
        fs::remove(pending);
    }
    auto* broker = dynamic_cast<KeyForge::IDeploymentSecretBroker*>(
        Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("keyforge"));
    KeyForge::RuntimeEnvironmentRequest request;
    request.requestorExtensionId = ExtensionId;
    request.targetId = "local-service";
    request.remoteReleasePath = staging.string();
    request.secretReferences = {{"MARIADB_ROOT_PASSWORD", plan.rootPasswordReference},
        {"MARIADB_PASSWORD", plan.applicationPasswordReference}};

    if (!broker || !broker->MaterializeRemoteRuntimeEnvironment(request).accepted ||
        !IsProtectedEnvironment(pending)) {
        if (fs::is_regular_file(fs::symlink_status(pending))) {
            fs::remove(pending);
        }
        throw DeploymentError("KeyForge could not materialize the protected MariaDB credentials.");
    }
    fs::rename(pending, environment);
}

void RequireTopology(const fs::path& project, const MariaDB::Plan& plan, bool apply) {
    const auto descriptor = Core::ExtensionRegistry::Instance().GetExtensionDescriptorPath(ExtensionId);
    if (descriptor.empty()) {
        throw DeploymentError("MariaDB extension content was not packaged.");
    }
    const auto content = fs::path(descriptor).parent_path() / "Content";
    EnsureFile(project / "compose.yaml", MariaDB::BuildCompose(plan), apply);
    EnsureFile(project / "init.sh", ReadText(content / "InfrastructureBoot/mariadb-init.sh", true), apply);
    EnsureFile(project / "runtime.sh", ReadText(content / "mariadb-runtime.sh", true), apply);
}

bool RunCompose(const fs::path& project, const std::string& name, const char* operation) {
    auto* terminal = dynamic_cast<CoreTerminal::ITerminalAgent*>(
        Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("terminalagent"));
    if (!terminal) {
        return false;
    }
    CoreTerminal::TerminalCommandRequest request;
    request.workingDirectory = project.string();
    request.command = "docker --host unix:///var/run/docker.sock compose --env-file /dev/null "
        "--project-name " + name + " -f compose.yaml " + operation;
    return terminal->ExecuteCommandSync(request).exitCode == 0;
}
#endif

std::string UtcNow() {
    const auto timestamp = std::chrono::system_clock::to_time_t(std::chrono::system_clock::now());
    std::tm utc {};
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

MariaDBOrchestratorModule::MariaDBOrchestratorModule() = default;
MariaDBOrchestratorModule::~MariaDBOrchestratorModule() = default;
void MariaDBOrchestratorModule::StartupModule() {}
void MariaDBOrchestratorModule::ShutdownModule() {}

std::vector<Core::FExtensionCliArgDescriptor> MariaDBOrchestratorModule::GetCliArgDescriptors() const {
    return {
        {"mariadb-validate", "Validate a local MariaDB deployment plan.", true},
        {"mariadb-apply", "Start the managed MariaDB deployment and verify application schema access.", true},
        {"mariadb-probe", "Verify readiness and application schema access for the saved deployment.", true},
        {"mariadb-stop", "Stop the managed MariaDB instance and retain its data volume.", true},
    };
}

void MariaDBOrchestratorModule::ApplyCliArgs(const std::vector<Core::FExtensionCliArg>& args) {
    for (const auto& arg : args) {
        const bool apply = arg.Flag == "mariadb-apply";
        const bool validate = arg.Flag == "mariadb-validate";
        const bool probe = arg.Flag == "mariadb-probe";
        if (!apply && !validate && !probe && arg.Flag != "mariadb-stop") {
            continue;
        }
        if (!MariaDB::IsDeploymentId(arg.Value)) {
            Report("Invalid MariaDB deployment identifier.", 100, false, true);
            continue;
        }
        MariaDB::Plan requested;
        requested.deploymentId = arg.Value;
        if (apply || validate) {
            requested = ReadPlan(arg.Value);
            const auto error = MariaDB::Validate(requested);
            if (!error.empty() || validate) {
                Report(error.empty() ? "MariaDB deployment plan is valid." : error, 100, false, !error.empty());
                continue;
            }
        }
#ifdef _WIN32
        Report("MariaDB runtime management requires a Linux host with Docker Compose and KeyForge.", 100, false, true);
#else
        try {
            const auto path = ProjectPath(arg.Value, apply);
            const ProjectLock lock(path);
            const auto project = LoadProject(path, requested, apply);
            RequireTopology(path, project.plan, apply);
            if (apply || probe) {
                RequireCredentials(path, project.plan, apply);
            }
            if (apply) {
                if (!RunCompose(path, project.name, "config --quiet")) {
                    Report("Docker Compose rejected the MariaDB deployment configuration.", 100, false, true);
                    continue;
                }
                Report("Starting MariaDB and verifying access to all three schemas.", 50, true);
                const bool ready = RunCompose(path, project.name, "up -d --wait --wait-timeout 120");
                SaveHealth(ready ? "healthy" : "unhealthy",
                    ready ? "MariaDB accepts application access to all three schemas." : "MariaDB readiness check failed.");
                Report(ready ? "MariaDB is ready." : "MariaDB readiness check failed.", 100, false, !ready);
            } else if (probe) {
                const bool ready = RunCompose(path, project.name, "exec -T mariadb sh /opt/celestia-mariadb/runtime.sh probe");
                SaveHealth(ready ? "healthy" : "unhealthy",
                    ready ? "MariaDB accepts application access to all three schemas." : "MariaDB readiness check failed.");
                Report(ready ? "MariaDB readiness check passed." : "MariaDB readiness check failed.", 100, false, !ready);
            } else {
                const bool stopped = RunCompose(path, project.name, "stop");
                if (stopped) {
                    SaveHealth("unknown", "The managed MariaDB deployment is stopped.");
                }
                Report(stopped ? "MariaDB stopped. Its volume is retained." : "MariaDB could not be stopped.",
                    100, false, !stopped);
            }
        } catch (const DeploymentError& error) {
            Report(error.what(), 100, false, true);
        } catch (...) {
            Report("Unable to access managed MariaDB deployment files.", 100, false, true);
        }
#endif
    }
}

Core::NovaCapabilityDescriptor MariaDBOrchestratorModule::GetCapabilityDescriptor() const {
    Core::NovaCapabilityDescriptor descriptor;
    descriptor.providerId = ExtensionId;
    descriptor.displayName = "MariaDB Orchestrator";
    descriptor.description = "Managed MariaDB deployment and schema readiness on the local container host.";
    descriptor.serviceCapabilities = {"mariadb.validate", "mariadb.apply", "mariadb.probe", "mariadb.stop"};
    return descriptor;
}

void MariaDBOrchestratorModule::SaveHealth(const char* status, const char* summary) {
    std::lock_guard<std::mutex> guard(healthMutex_);
    health_ = {status, summary, UtcNow()};
}

Core::NovaHealthSnapshot MariaDBOrchestratorModule::GetHealthSnapshot() const {
    std::lock_guard<std::mutex> guard(healthMutex_);
    return health_;
}
