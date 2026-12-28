#include "PostgreSQLOrchestrator.h"

#include "Core/ExtensionRegistry.h"
#include "Core/ProgressTracker.h"
#include "json.hpp"

#include <iostream>
#include <stdexcept>

#ifndef _WIN32
#include "../../../Networking/Compose.h"
#include "KeyForgeDeploymentContracts.h"
#include <fstream>
#endif

namespace {
using Json = nlohmann::json;
constexpr auto ExtensionId = "postgresqlorchestrator";

#ifndef _WIN32
namespace fs = std::filesystem;
namespace Private = Core::PrivateDirectory;

fs::path Directory(const std::string& name, bool create) {
    if (name.empty() || name.size() > 40 || name.front() == '-' ||
        name.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789-") != std::string::npos)
        throw std::invalid_argument("Invalid PostgreSQL instance identifier.");
    const auto root = Private::Require(Private::Root("CELESTIA_RUNTIME_ROOT") / "postgresql", create);
    return Private::Require(root / name, create);
}

std::string Project(const std::string& name) { return "celestia-postgres-" + name; }

void StageCredentials(const fs::path& directory, const std::string& name) {
    const auto input = Private::Require(directory / "input", true);
    auto* broker = dynamic_cast<KeyForge::IDeploymentSecretBroker*>(
        Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("keyforge"));
    KeyForge::RuntimeEnvironmentRequest request;
    request.requestorExtensionId = ExtensionId;
    request.targetId = "local-service";
    request.remoteReleasePath = input.string();
    const auto prefix = "keyforge://postgresql/" + name;
    request.secretReferences = {{"ADMIN", prefix + "/admin"}, {"APPLICATION", prefix + "/application"}};
    if (!broker || !broker->MaterializeRemoteRuntimeEnvironment(request).accepted)
        throw std::runtime_error("Missing PostgreSQL administrator or application credential.");
    const auto source = input / ".env";
    std::string content;
    try {
        content = Private::Read(source, 2048);
    } catch (...) {
        fs::remove(source);
        throw;
    }
    fs::remove(source);
    std::istringstream lines(content);
    std::string admin, app;
    if (!std::getline(lines, admin) || !std::getline(lines, app) || lines.peek() != EOF ||
        admin.rfind("ADMIN=", 0) || app.rfind("APPLICATION=", 0))
        throw std::runtime_error("Invalid PostgreSQL credentials.");
    admin.erase(0, 6);
    app.erase(0, 12);
    const auto valid = [](const std::string& s) {
        return s.size() >= 32 && s.size() <= 256 &&
               s.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-") == std::string::npos;
    };
    if (!valid(admin) || !valid(app) || admin == app)
        throw std::invalid_argument("Use distinct 32 to 256 character base64url or hex PostgreSQL passwords.");
    const auto target = directory / "credentials";
    if (!fs::exists(target)) Private::Write(target, content);
    else if (Private::Read(target) != content)
        throw std::runtime_error("Changing a live PostgreSQL credential requires an explicit database rotation.");
}

void Prepare(const fs::path& directory, const std::string& name) {
    StageCredentials(directory, name);
    const auto descriptor = Core::ExtensionRegistry::Instance().GetExtensionDescriptorPath(ExtensionId);
    for (const auto* asset : {"start-database", "init-application.sql"}) {
        std::ifstream input(fs::path(descriptor).parent_path() / "Content" / asset, std::ios::binary);
        if (!input || descriptor.empty()) throw std::runtime_error("Missing PostgreSQL bootstrap assets.");
        Private::Write(directory / asset, std::string(std::istreambuf_iterator<char>(input), {}));
        if (chmod((directory / asset).c_str(), 0644)) throw std::runtime_error("Cannot publish PostgreSQL scripts.");
    }
    Json service{
        {"image", "postgres:17-alpine"}, {"restart", "unless-stopped"},
        {"entrypoint", {"/bin/sh", "/run/start-database"}},
        {"environment", {{"POSTGRES_PASSWORD_FILE", "/run/private/admin"}, {"POSTGRES_DB", "celestia"},
                          {"POSTGRES_INITDB_ARGS", "--auth-host=scram-sha-256"}}},
        {"networks", {"private"}}, {"tmpfs", {"/run/private:mode=0700,noexec,nosuid,nodev"}},
        {"volumes", {"data:/var/lib/postgresql/data",
            (directory / "start-database").string() + ":/run/start-database:ro",
            (directory / "credentials").string() + ":/run/keyforge/credentials:ro",
            (directory / "init-application.sql").string() + ":/docker-entrypoint-initdb.d/10-app.sql:ro"}},
        {"healthcheck", {{"test", {"CMD", "/bin/sh", "/run/start-database", "probe"}},
                         {"interval", "3s"}, {"timeout", "3s"}, {"retries", 10}, {"start_period", "20s"}}}
    };
    const Json volume{{"labels", {{"net.epicnova.celestia.runtime", directory.string()}}}};
    const Json manifest{{"services", {{"database", service}}}, {"volumes", {{"data", volume}}},
                        {"networks", {{"private", {{"internal", true}}}}}};
    Private::Write(directory / "compose.json", manifest.dump(2));
}

void CheckVolume(const fs::path& directory, const std::string& project, bool initial) {
    const auto marker = directory / "volume-id";
    const auto name = project + "_data";
    const auto inspect = Core::LocalProcess::Run(Networking::Tool("docker"),
        {"volume", "inspect", name, "--format", "{{index .Labels \"net.epicnova.celestia.runtime\"}}\n{{.CreatedAt}}"});
    if (inspect.exitCode || !inspect.error.empty()) {
        if (initial && !fs::exists(marker) && inspect.output.find("no such volume") != std::string::npos) return;
        throw std::runtime_error("Expected PostgreSQL volume unavailable. Check the engine and restore the data first.");
    }
    if (inspect.output.rfind(directory.string() + "\n", 0) != 0 ||
        (fs::exists(marker) && Private::Read(marker) != inspect.output))
        throw std::runtime_error("Refusing to attach a different PostgreSQL volume.");
    if (!initial && !fs::exists(marker)) Private::Write(marker, inspect.output);
}

void EnsureRunning(const fs::path& directory, const std::string& project) {
    CheckVolume(directory, project, true);
    // A joining mail node must not restart the database used by its peers.
    auto arguments = Networking::ComposeArguments(directory, project);
    arguments.insert(arguments.end(), {"up", "-d", "--wait", "--wait-timeout", "90", "--no-recreate"});
    Core::LocalProcess::Options options;
    options.timeout = std::chrono::minutes(3);
    options.workingDirectory = directory.string();
    const auto result = Core::LocalProcess::Run(Networking::Tool("docker"), arguments, options);
    if (result.exitCode || !result.error.empty())
        throw std::runtime_error("PostgreSQL did not reach authenticated readiness. Check the engine, mounts and credentials.");
    CheckVolume(directory, project, false);
}

Json Execute(PostgreSQLOrchestratorModule& module, const std::string& flag, const std::string& name) {
    const auto project = Project(name);
    if (flag == "postgresql-status" || flag == "postgresql-down") {
        const auto directory = Directory(name, false);
        const Private::Lock lock(directory);
        if (flag == "postgresql-status") return Networking::Compose(directory, project, "status");
        CheckVolume(directory, project, true);
        const auto clients = Core::LocalProcess::Run(Networking::Tool("docker"),
            {"network", "inspect", project + "_private", "--format", "{{len .Containers}}"});
        if (clients.exitCode || (clients.output != "1\n" && clients.output != "0\n"))
            throw std::runtime_error("Stop attached workloads before shutting down a managed database.");
        return Networking::Compose(directory, project, "down");
    }
    if (flag != "postgresql-up" && flag != "postgresql-prepare")
        throw std::invalid_argument("Unknown PostgreSQL action.");
    const auto instance = module.PreparePostgreSQL(name, flag == "postgresql-up");
    return {{"status", flag == "postgresql-up" ? "healthy" : "prepared"}, {"project", project},
            {"network", instance.network}, {"host", instance.host}, {"database", instance.database}, {"user", instance.user}};
}
#endif
} // namespace

PostgreSQL::Instance PostgreSQLOrchestratorModule::PreparePostgreSQL(const std::string& name, bool start) {
#ifndef _WIN32
    const auto directory = Directory(name, true);
    const Private::Lock lock(directory);
    Prepare(directory, name);
    const auto project = Project(name);
    if (start) EnsureRunning(directory, project);
    return {project + "_private", "database", "celestia", "celestia", "keyforge://postgresql/" + name + "/application"};
#else
    throw std::runtime_error("Managed PostgreSQL requires Linux.");
#endif
}

void PostgreSQLOrchestratorModule::StopPostgreSQL(const std::string& name) {
#ifndef _WIN32
    Execute(*this, "postgresql-down", name);
#else
    throw std::runtime_error("Managed PostgreSQL requires Linux.");
#endif
}

std::vector<Core::FExtensionCliArgDescriptor> PostgreSQLOrchestratorModule::GetCliArgDescriptors() const {
    return {{"postgresql-prepare", "Prepare a private PostgreSQL instance and application role.", true},
            {"postgresql-up", "Start or verify the database without recreating healthy peers.", true},
            {"postgresql-status", "Read PostgreSQL container and health state.", true},
            {"postgresql-down", "Stop a detached PostgreSQL instance and retain data.", true}};
}

void PostgreSQLOrchestratorModule::ApplyCliArgs(const std::vector<Core::FExtensionCliArg>& args) {
    try {
        if (args.size() != 1) throw std::invalid_argument("Supply one PostgreSQL action.");
#ifndef _WIN32
        std::cout << Execute(*this, args.front().Flag, args.front().Value).dump() + '\n' << std::flush;
#else
        throw std::runtime_error("Managed PostgreSQL requires Linux.");
#endif
        Core::ProgressTracker::Publish({"postgresql", ExtensionId, "PostgreSQL action completed.", 100, false, false});
    } catch (const std::exception& error) {
        std::cout << Json{{"status", "failed"}, {"error", error.what()}}.dump() + '\n' << std::flush;
        Core::ProgressTracker::Publish({"postgresql", ExtensionId, "PostgreSQL action failed.", 100, false, true});
    }
}

Core::NovaCapabilityDescriptor PostgreSQLOrchestratorModule::GetCapabilityDescriptor() const {
    Core::NovaCapabilityDescriptor descriptor;
    descriptor.providerId = ExtensionId;
    descriptor.displayName = "PostgreSQL";
    descriptor.description = "Private PostgreSQL with an isolated workload role.";
    descriptor.serviceCapabilities = {"postgresql.prepare", "postgresql.up", "postgresql.down", "postgresql.status"};
    return descriptor;
}

Core::NovaHealthSnapshot PostgreSQLOrchestratorModule::GetHealthSnapshot() const {
    return {"unknown", "Use --postgresql-status with the instance name.", {}};
}

NOVA_DECLARE_MODULE_FACTORY(NOVA_EXPORT, PostgreSQLOrchestratorModule)
