#include "Utils/LocalProcess.h"

#include <array>
#include <chrono>
#include <climits>
#include <string_view>
#include <utility>

#if defined(_WIN32)
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#else
#include <cerrno>
#include <csignal>
#include <fcntl.h>
#include <poll.h>
#include <spawn.h>
#include <sys/wait.h>
#include <unistd.h>
#ifdef __linux__
#include <sys/mman.h>
#endif
#if defined(__APPLE__)
#include <crt_externs.h>
#else
extern char** environ;
#endif
#endif

namespace Core::LocalProcess {
namespace {
Result Failed() { return {-1, {}, "The local process could not start or complete."}; }

bool Cancelled(const Options& options) {
    return options.cancellation && options.cancellation->load();
}

bool ReadOutput(Result& result, const Options& options, std::string_view chunk) {
    if (chunk.size() > options.outputLimit - result.output.size()) {
        result.error = "The local process exceeded its output limit.";
        return false;
    }
    result.output.append(chunk);
    if (options.onOutput) {
        try {
            options.onOutput(chunk);
        } catch (...) {
            result.error = "The local output receiver could not continue.";
            return false;
        }
    }
    return true;
}

Result Interrupted(Result result, const Options& options, const std::chrono::steady_clock::time_point& deadline) {
    if (result.error.empty()) {
        if (Cancelled(options)) {
            result.error = "The local process was cancelled.";
        } else if (std::chrono::steady_clock::now() >= deadline) {
            result.error = "The local process exceeded its time limit.";
        } else {
            result.error = "The local process could not complete.";
        }
    }
    return result;
}

#if defined(_WIN32)
struct Handle {
    HANDLE value;
    ~Handle() { if (value && value != INVALID_HANDLE_VALUE) CloseHandle(value); }
};

std::wstring Wide(std::string_view value) {
    if (value.empty()) return {};
    const auto size = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, value.data(), static_cast<int>(value.size()), nullptr, 0);
    if (size <= 0) return {};
    std::wstring result(size, L'\0');
    if (MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, value.data(), static_cast<int>(value.size()), result.data(), size) == 0) return {};
    return result;
}

std::wstring Quote(const std::wstring& value) {
    std::wstring quoted(1, L'"');
    std::size_t slashes = 0;
    for (wchar_t character : value) {
        if (character == L'\\') {
            ++slashes;
            continue;
        }
        quoted.append(character == L'"' ? slashes * 2 + 1 : slashes, L'\\');
        quoted.push_back(character);
        slashes = 0;
    }
    quoted.append(slashes * 2, L'\\');
    quoted.push_back(L'"');
    return quoted;
}

std::wstring ResolveExecutable(const std::string& name) {
    if (name == "cmd.exe") {
        std::wstring systemPath(32768, L'\0');
        const auto size = GetSystemDirectoryW(systemPath.data(), static_cast<UINT>(systemPath.size()));
        if (size == 0 || size >= systemPath.size()) return {};
        systemPath.resize(size);
        return systemPath + L"\\cmd.exe";
    }
    std::wstring search(32768, L'\0');
    const auto searchSize = GetEnvironmentVariableW(L"PATH", search.data(), static_cast<DWORD>(search.size()));
    if (searchSize == 0 || searchSize >= search.size()) return {};
    search.resize(searchSize);
    const auto nativeName = Wide(name);
    if (nativeName.empty()) return {};
    std::wstring executable(32768, L'\0');
    const auto found = SearchPathW(search.c_str(), nativeName.c_str(), L".exe",
                                   static_cast<DWORD>(executable.size()), executable.data(), nullptr);
    if (found == 0 || found >= executable.size()) return {};
    executable.resize(found);
    return executable;
}

Result RunNative(const std::string& name, const std::vector<std::string>& arguments, const Options& options,
                 const std::string* shellCommand) {
    const auto executable = ResolveExecutable(name);
    if (executable.empty()) return Failed();
    auto command = Quote(executable);
    for (const auto& argument : arguments) {
        const auto wide = Wide(argument);
        if (wide.empty() && !argument.empty()) return Failed();
        command += L" " + Quote(wide);
    }
    if (shellCommand) {
        const auto wide = Wide(*shellCommand);
        if (wide.empty()) return Failed();
        command += L" /d /s /c \"" + wide + L"\"";
    }
    if (command.size() >= 32767) return Failed();
    const auto directory = Wide(options.workingDirectory);
    if (directory.empty() && !options.workingDirectory.empty()) return Failed();
    SECURITY_ATTRIBUTES attributes{sizeof(attributes), nullptr, TRUE};
    HANDLE inputPipe = nullptr, outputPipe = nullptr;
    if (!CreatePipe(&inputPipe, &outputPipe, &attributes, 0)) return Failed();
    const Handle reader{inputPipe}, writer{outputPipe};
    const Handle input{CreateFileW(L"NUL", GENERIC_READ, FILE_SHARE_READ, &attributes, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr)};
    if (!SetHandleInformation(reader.value, HANDLE_FLAG_INHERIT, 0) || input.value == INVALID_HANDLE_VALUE) return Failed();
    struct AttributeList {
        SIZE_T size = 0;
        std::vector<unsigned char> storage;
        LPPROC_THREAD_ATTRIBUTE_LIST value = nullptr;
        ~AttributeList() { if (value) DeleteProcThreadAttributeList(value); }
    } processAttributes;
    InitializeProcThreadAttributeList(nullptr, 1, 0, &processAttributes.size);
    if (!processAttributes.size) return Failed();
    processAttributes.storage.resize(processAttributes.size);
    const auto list = reinterpret_cast<LPPROC_THREAD_ATTRIBUTE_LIST>(processAttributes.storage.data());
    if (!InitializeProcThreadAttributeList(list, 1, 0, &processAttributes.size)) return Failed();
    processAttributes.value = list;
    HANDLE inherited[] = {input.value, writer.value};
    if (!UpdateProcThreadAttribute(list, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
                                   inherited, sizeof(inherited), nullptr, nullptr)) return Failed();

    STARTUPINFOEXW startup{};
    startup.StartupInfo.cb = sizeof(startup);
    startup.StartupInfo.dwFlags = STARTF_USESTDHANDLES;
    startup.StartupInfo.hStdInput = input.value;
    startup.StartupInfo.hStdOutput = startup.StartupInfo.hStdError = writer.value;
    startup.lpAttributeList = list;
    PROCESS_INFORMATION process{};
    const Handle job{CreateJobObjectW(nullptr, nullptr)};
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits{};
    limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    if (!job.value || !SetInformationJobObject(job.value, JobObjectExtendedLimitInformation, &limits, sizeof(limits)) ||
        !CreateProcessW(executable.c_str(), command.data(), nullptr, nullptr, TRUE,
                        CREATE_SUSPENDED | CREATE_NO_WINDOW | EXTENDED_STARTUPINFO_PRESENT,
                        nullptr, directory.empty() ? nullptr : directory.c_str(), &startup.StartupInfo, &process)) {
        return Failed();
    }
    const Handle child{process.hProcess}, thread{process.hThread};
    if (!AssignProcessToJobObject(job.value, child.value) || ResumeThread(thread.value) == static_cast<DWORD>(-1)) {
        TerminateProcess(child.value, 1);
        WaitForSingleObject(child.value, INFINITE);
        return Failed();
    }
    Result result;
    std::array<char, 4096> buffer{};
    const auto deadline = std::chrono::steady_clock::now() + options.timeout;
    while (!Cancelled(options) && std::chrono::steady_clock::now() < deadline) {
        DWORD available = 0, size = 0;
        if (!PeekNamedPipe(reader.value, nullptr, 0, nullptr, &available, nullptr)) break;
        if (available > 0) {
            const auto chunk = available < buffer.size() ? available : static_cast<DWORD>(buffer.size());
            if (!ReadFile(reader.value, buffer.data(), chunk, &size, nullptr) ||
                !ReadOutput(result, options, std::string_view(buffer.data(), size))) break;
        } else if (WaitForSingleObject(child.value, 20) == WAIT_OBJECT_0) {
            if (!PeekNamedPipe(reader.value, nullptr, 0, nullptr, &available, nullptr) || available != 0) continue;
            DWORD exit = 0;
            if (!GetExitCodeProcess(child.value, &exit) || exit > static_cast<DWORD>(INT_MAX)) break;
            result.exitCode = static_cast<int>(exit);
            return result;
        }
    }
    TerminateJobObject(job.value, 1);
    WaitForSingleObject(child.value, INFINITE);
    return Interrupted(std::move(result), options, deadline);
}
#else
struct Descriptor {
    int value;
    ~Descriptor() { Close(); }
    void Close() { if (value >= 0) close(value); value = -1; }
};

Result RunNative(const std::string& executable, const std::vector<std::string>& arguments, const Options& options,
                 int input = -1) {
    int pipeEnds[2];
#if defined(__linux__)
    if (pipe2(pipeEnds, O_CLOEXEC) != 0) return Failed();
#else
    if (pipe(pipeEnds) != 0) return Failed();
#endif
    Descriptor reader{pipeEnds[0]}, writer{pipeEnds[1]};
    for (auto* fd : {&reader, &writer}) {
        if (fd->value <= STDERR_FILENO) {
            const int replacement = fcntl(fd->value, F_DUPFD_CLOEXEC, STDERR_FILENO + 1);
            if (replacement == -1) return Failed();
            fd->Close();
            fd->value = replacement;
        }
    }
    if (fcntl(reader.value, F_SETFD, FD_CLOEXEC) == -1 || fcntl(writer.value, F_SETFD, FD_CLOEXEC) == -1 ||
        fcntl(reader.value, F_SETFL, O_NONBLOCK) == -1) return Failed();
    auto values = arguments;
    values.insert(values.begin(), executable);
    std::vector<char*> argv;
    for (auto& value : values) argv.push_back(value.data());
    argv.push_back(nullptr);
    struct Actions {
        posix_spawn_file_actions_t value;
        bool ready = posix_spawn_file_actions_init(&value) == 0;
        ~Actions() { if (ready) posix_spawn_file_actions_destroy(&value); }
    } actions;
    struct Attributes {
        posix_spawnattr_t value;
        bool ready = posix_spawnattr_init(&value) == 0;
        ~Attributes() { if (ready) posix_spawnattr_destroy(&value); }
    } attributes;
    if (!actions.ready || !attributes.ready ||
        (!options.workingDirectory.empty() &&
         posix_spawn_file_actions_addchdir_np(&actions.value, options.workingDirectory.c_str()) != 0) ||
        (input < 0 ? posix_spawn_file_actions_addopen(&actions.value, STDIN_FILENO, "/dev/null", O_RDONLY, 0)
                   : posix_spawn_file_actions_adddup2(&actions.value, input, STDIN_FILENO)) != 0 ||
        posix_spawn_file_actions_adddup2(&actions.value, writer.value, STDOUT_FILENO) != 0 ||
        posix_spawn_file_actions_adddup2(&actions.value, writer.value, STDERR_FILENO) != 0 ||
        posix_spawn_file_actions_addclose(&actions.value, reader.value) != 0 ||
        posix_spawn_file_actions_addclose(&actions.value, writer.value) != 0 ||
        posix_spawnattr_setflags(&attributes.value, POSIX_SPAWN_SETPGROUP) != 0 ||
        posix_spawnattr_setpgroup(&attributes.value, 0) != 0) return Failed();
    pid_t child = 0;
#if defined(__APPLE__)
    auto** environment = *_NSGetEnviron();
#else
    auto** environment = environ;
#endif
    if (posix_spawnp(&child, argv.front(), &actions.value, &attributes.value, argv.data(), environment) != 0) return Failed();
    writer.Close();
    struct Child {
        pid_t pid;
        ~Child() {
            if (pid > 0) {
                kill(-pid, SIGKILL);
                Reap();
            }
        }
        int Reap() {
            int status = 0;
            pid_t outcome;
            do { outcome = waitpid(pid, &status, 0); } while (outcome < 0 && errno == EINTR);
            pid = -1;
            return outcome > 0 && WIFEXITED(status) ? WEXITSTATUS(status) : -1;
        }
    } process{child};
    Result result;
    std::array<char, 4096> buffer{};
    const auto deadline = std::chrono::steady_clock::now() + options.timeout;
    bool drained = false;
    while (!Cancelled(options) && std::chrono::steady_clock::now() < deadline) {
        const auto size = read(reader.value, buffer.data(), buffer.size());
        if (size > 0) {
            if (!ReadOutput(result, options, std::string_view(buffer.data(), static_cast<std::size_t>(size)))) break;
        } else if (size == 0) drained = true;
        else if (errno != EAGAIN && errno != EINTR) break;
        if (drained) {
            siginfo_t info{};
            if (waitid(P_PID, static_cast<id_t>(child), &info, WEXITED | WNOHANG | WNOWAIT) != 0) {
                if (errno != EINTR) break;
            } else if (info.si_pid == child) {
                result.exitCode = process.Reap();
                return result;
            }
        }
        if (size <= 0) {
            pollfd watch{reader.value, POLLIN, 0};
            if (drained) poll(nullptr, 0, 20);
            else poll(&watch, 1, 20);
        }
    }
    return Interrupted(std::move(result), options, deadline);
}
#endif

Result Execute(const std::string& executable, const std::vector<std::string>& arguments, const Options& options,
               int input = -1) {
    if (arguments.size() > 66 || executable.empty() || executable.size() > 4096 ||
        executable.find('\0') != std::string::npos || options.workingDirectory.size() > 4096 ||
        options.workingDirectory.find('\0') != std::string::npos || Cancelled(options)) return Failed();
    std::size_t total = 0;
    for (const auto& argument : arguments) {
        if (argument.size() > 4096 || argument.find('\0') != std::string::npos) return Failed();
        total += argument.size();
        if (total > 16384) return Failed();
    }
#if defined(_WIN32)
    return RunNative(executable, arguments, options, nullptr);
#else
    return RunNative(executable, arguments, options, input);
#endif
}
} // namespace

Result Run(const std::string& executable, const std::vector<std::string>& arguments, const Options& options) {
    return Execute(executable, arguments, options);
}

#ifdef __linux__
Result RunWithInput(const std::string& executable, const std::vector<std::string>& arguments,
                    std::string_view input, const Options& options) {
    if (input.size() > 1024 * 1024) return Failed();
    Descriptor fd{memfd_create("nova-stdin", MFD_CLOEXEC | MFD_ALLOW_SEALING)};
    if (fd.value <= STDERR_FILENO) return Failed();
    while (!input.empty()) {
        const auto size = write(fd.value, input.data(), input.size());
        if (size < 0 && errno == EINTR) continue;
        if (size <= 0) return Failed();
        input.remove_prefix(static_cast<std::size_t>(size));
    }
    if (lseek(fd.value, 0, SEEK_SET) < 0 ||
        fcntl(fd.value, F_ADD_SEALS, F_SEAL_WRITE | F_SEAL_GROW | F_SEAL_SHRINK | F_SEAL_SEAL) < 0) return Failed();
    return Execute(executable, arguments, options, fd.value);
}
#endif

Result RunShell(const std::string& command, const Options& options) {
    if (command.empty() || command.size() > 16384 || command.find('\0') != std::string::npos ||
        options.workingDirectory.size() > 4096 || options.workingDirectory.find('\0') != std::string::npos ||
        Cancelled(options)) return Failed();
#if defined(_WIN32)
    return RunNative("cmd.exe", {}, options, &command);
#else
    return RunNative("/bin/sh", {"-c", command}, options);
#endif
}

} // namespace Core::LocalProcess
