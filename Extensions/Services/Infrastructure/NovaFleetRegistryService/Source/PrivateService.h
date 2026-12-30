#pragma once

#include "Core/ExtensionRegistry.h"
#include "Core/IExtensionInterface.h"
#include "Core/ModuleAPI.h"
#include "Core/ProgressTracker.h"
#include "ExtensionSpecific/IExtensionCliProvider.h"
#include "ExtensionSpecific/INovaCapabilityProvider.h"
#include "SchemaEditor.h"
#include "LocalManagementEditor.h"
#include "json.hpp"

#include <chrono>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <mutex>
#include <stdexcept>
#ifdef __linux__
#include <cerrno>
#include <csignal>
#include <fcntl.h>
#include <poll.h>
#include <spawn.h>
#include <sys/wait.h>
#include <unistd.h>
#endif

namespace NovaPrivate {
using Json = nlohmann::json;
namespace fs = std::filesystem;

// Service workers run in an isolated interpreter. CLI requests are limited to
// public action identifiers. Only the worker opens the private credentials.
class Service : public IExtensionInterface, public Core::IExtensionCliProvider,
#ifdef __linux__
                public CanvasCore::ILocalManagementEditor,
#endif
                public Core::INovaCapabilityProvider {
    const std::string id, prefix;
    const char* const configKey;
#ifdef __linux__
    mutable std::mutex guard;
    mutable pid_t worker = -1;
    bool started = false;

    bool running() const {
        if (worker < 1) return false;
        int status = 0;
        pid_t done;
        do { done = waitpid(worker, &status, WNOHANG); } while (done < 0 && errno == EINTR);
        if (!done) return true;
        worker = -1;
        return false;
    }

    static void stop(pid_t& child) {
        if (child < 1) return;
        kill(child, SIGTERM);
        while (waitpid(child, nullptr, 0) < 0 && errno == EINTR) {}
        child = -1;
    }

    static std::string readFile(const fs::path& path) {
        if (!fs::is_regular_file(path) || fs::file_size(path) > 8192)
            throw std::invalid_argument("Invalid action or schema.");
        std::ifstream file(path);
        if (!file) throw std::invalid_argument("Missing action or schema.");
        return {std::istreambuf_iterator<char>(file), {}};
    }

    Json action(const Json& request) const {
        if (request.size() != 1 || !request.at("actions").is_array() || request.at("actions").size() != 1)
            throw std::invalid_argument("Choose one action.");
        const Json& item = request.at("actions").at(0);
        const auto op = item.at("operation").get<std::string>();
        const bool valid = prefix == "fleet" ?
            ((op == "list" && (item.size() == 1 || (item.size() == 2 && item.contains("host")))) ||
             ((op == "assign" || op == "reconcile") && item.size() == 3 && item.contains("host") && item.contains("role"))) :
            (item.size() == 2 && ((op == "latest" && item.contains("role")) || (op == "publish" && item.contains("bundle"))));
        if (!valid) throw std::invalid_argument("Fields do not match the selected operation.");
        for (const auto& value : item) {
            const auto text = value.get<std::string>();
            if (text.empty() || text.size() > 63 || text[0] == '.' || text[0] == '-' ||
                text.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789.-") != std::string::npos)
                throw std::invalid_argument("Expected a lowercase identifier.");
        }
        return item;
    }

    Json run(const fs::path& entry, bool serve, const Json& request) {
        const auto* path = std::getenv(configKey);
        if (!path || !fs::path(path).is_absolute())
            throw std::invalid_argument("Missing absolute private service configuration.");
        if (running()) throw std::runtime_error("Worker is already running.");
        std::vector<std::string> args{"/usr/bin/python3", "-I", "-B", "-u", entry.string(),
                                      serve ? "serve" : "admin", path};
        if (!serve) args.push_back(request.dump());
        std::vector<char*> argv;
        for (auto& arg : args) argv.push_back(arg.data());
        argv.push_back(nullptr);
        char search[] = "PATH=/usr/bin:/bin", lang[] = "LANG=C.UTF-8";
        std::string parent = "NOVA_SUPERVISOR_PID=" + std::to_string(getpid());
        char* env[] = {search, lang, parent.data(), nullptr};
        int channel[2];
        if (pipe2(channel, O_CLOEXEC)) throw std::runtime_error("Cannot create worker pipe.");
        posix_spawn_file_actions_t files;
        int error = posix_spawn_file_actions_init(&files);
        pid_t child = -1;
        if (!error) {
            error = posix_spawn_file_actions_adddup2(&files, channel[1], STDOUT_FILENO);
            if (!error) error = posix_spawn_file_actions_addopen(&files, STDIN_FILENO, "/dev/null", O_RDONLY, 0);
#if defined(__GLIBC__) && defined(__GLIBC_PREREQ)
#if __GLIBC_PREREQ(2, 34)
            if (!error) error = posix_spawn_file_actions_addclosefrom_np(&files, 3);
#endif
#endif
            if (!error) error = posix_spawn(&child, argv.front(), &files, nullptr, argv.data(), env);
            posix_spawn_file_actions_destroy(&files);
        }
        close(channel[1]);
        if (error) { close(channel[0]); throw std::runtime_error("Could not start worker."); }
        try {
            using namespace std::chrono;
            const auto end = steady_clock::now() + seconds(serve ? 12 : 300);
            std::string line;
            while (line.find('\n') == std::string::npos) {
                const auto left = duration_cast<milliseconds>(end - steady_clock::now()).count();
                pollfd fd{channel[0], POLLIN, 0};
                const auto ready = left > 0 ? poll(&fd, 1, static_cast<int>(left)) : 0;
                if (ready < 0 && errno == EINTR) continue;
                if (ready <= 0) throw std::runtime_error("Worker timeout.");
                char data[4096];
                const auto count = read(channel[0], data, sizeof(data));
                if (count < 0 && errno == EINTR) continue;
                if (count <= 0 || line.size() + count > 1024 * 1024)
                    throw std::runtime_error("Invalid worker response.");
                line.append(data, count);
            }
            auto reply = Json::parse(line.substr(0, line.find('\n')));
            if (!reply.is_object() || reply.value("status", "") == "failed" ||
                (serve && reply.value("status", "") != "listening"))
                throw std::runtime_error("Service refused request.");
            if (serve) {
                worker = child;
                started = true;
            } else {
                int status = 0;
                pid_t done;
                do { done = waitpid(child, &status, 0); } while (done < 0 && errno == EINTR);
                child = -1;
                if (done < 0 || !WIFEXITED(status) || WEXITSTATUS(status))
                    throw std::runtime_error("Worker failed.");
            }
            close(channel[0]);
            return reply;
        } catch (...) {
            close(channel[0]);
            stop(child);
            throw;
        }
    }

    Json command(const Core::FExtensionCliArg& arg, const CanvasCore::LocalAccess& local = {}) {
        const auto descriptor = Core::ExtensionRegistry::Instance().GetExtensionDescriptorPath(id);
        if (descriptor.empty()) throw std::runtime_error("Missing deployment assets.");
        const auto content = fs::path(descriptor).parent_path() / "Content";
        const bool serve = arg.Flag == prefix + "-serve";
        Json request;
        if (arg.Flag == prefix + "-edit") {
            auto* editor = dynamic_cast<CanvasCore::ISchemaEditor*>(
                Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("canvascore"));
            if (!editor || !isatty(STDIN_FILENO) || !isatty(STDOUT_FILENO))
                throw std::runtime_error("An interactive CanvasCore terminal is required.");
            const auto result = editor->EditCollection({"Celestia / " + prefix,
                readFile(content / "management.schema.json"), "actions", R"({"actions":[]})",
                [this](const std::string& data) -> std::string {
                    try { action(Json::parse(data)); return {}; }
                    catch (const std::invalid_argument& e) { return e.what(); }
                    catch (...) { return "Invalid management action."; }
                }});
            if (!result || (local && !local())) return {{"status", "cancelled"}};
            request = action(Json::parse(*result));
        } else if (arg.Flag == prefix + "-admin") {
            request = action(Json::parse(readFile(arg.Value)));
        } else if (!serve) throw std::invalid_argument("Unknown service operation.");
        std::lock_guard lock(guard);
        if (local && !local()) return {{"status", "cancelled"}};
        return run(content / "Runtime" / (prefix + "_service.py"), serve, request);
    }
#endif

public:
    Service(std::string provider, std::string service, const char* config)
        : id(std::move(provider)), prefix(std::move(service)), configKey(config) {}
    ~Service() override { ShutdownModule(); }
    void StartupModule() override {}
    void ShutdownModule() override {
#ifdef __linux__
        std::lock_guard lock(guard);
        if (running()) stop(worker);
#endif
    }

#ifdef __linux__
    CanvasCore::LocalEditResult EditLocal(const std::string& target, const CanvasCore::LocalAccess& local) override {
        using CanvasCore::EditOutcome;
        if (!target.empty() || !local()) return {EditOutcome::Cancelled, {}};
        const auto result = command({prefix + "-edit", ""}, local);
        if (result.value("status", "") == "cancelled") return {EditOutcome::Cancelled, {}};
        if (prefix == "fleet" && result.contains("items")) {
            const auto& items = result.at("items");
            CanvasCore::LocalEditResult reply{EditOutcome::Completed, std::to_string(items.size()) + " host roles."};
            for (const auto& item : items) {
                const auto version = [&](const char* key) {
                    return item.at(key).is_null() ? std::string("none") : item.at(key).get<std::string>();
                };
                reply.entries.emplace_back(item.at("host").get<std::string>() + " · " + item.at("role").get<std::string>(),
                    std::string(item.at("assigned").get<bool>() ? "Assigned" : "Unassigned") +
                    " · Active " + version("activeVersion") + " · Target " + version("targetVersion"));
            }
            return reply;
        }
        if (prefix == "package" && result.contains("release")) {
            const auto& release = result.at("release");
            if (release.is_null()) return {EditOutcome::Completed, "No release available for this role."};
            return {EditOutcome::Completed, release.at("package").get<std::string>() + " · " +
                    release.at("version").get<std::string>() + " · " + release.at("channel").get<std::string>()};
        }
        return {EditOutcome::Completed, "Private " + prefix + " request completed."};
    }
#endif
    std::vector<Core::FExtensionCliArgDescriptor> GetCliArgDescriptors() const override {
        return {{prefix + "-serve", "Start the private " + prefix + " service in service mode.", false},
                {prefix + "-admin", "Apply one " + prefix + " action from a JSON file.", true},
                {prefix + "-edit", "Open the " + prefix + " management form.", false}};
    }
    void ApplyCliArgs(const std::vector<Core::FExtensionCliArg>& args) override {
        if (args.empty()) return;
        bool failed = true;
        try {
#ifdef __linux__
            if (args.size() == 1) {
                const auto result = command(args.front());
                std::cout << result.dump() + '\n' << std::flush;
                failed = false;
            }
#endif
        } catch (...) {}
        if (failed) std::cout << R"({"status":"failed","error":"private-service-action-failed"})" << std::endl;
        Core::ProgressTracker::Publish({prefix, id, failed ? "Action failed." : "Action completed.", 100, false, failed});
    }

    Core::NovaCapabilityDescriptor GetCapabilityDescriptor() const override {
        Core::NovaCapabilityDescriptor result;
        result.providerId = id;
        result.displayName = prefix;
        result.serviceCapabilities = {prefix + ".serve", prefix + ".edit", prefix + ".admin"};
        result.healthEndpoints = {"/healthz"};
        return result;
    }

    Core::NovaHealthSnapshot GetHealthSnapshot() const override {
#ifdef __linux__
        std::lock_guard lock(guard);
        if (running()) return {"healthy", "Private service worker running.", ""};
        if (started) return {"unhealthy", "Private service worker stopped.", ""};
#endif
        return {"unknown", "Private service inactive.", ""};
    }
};
}
