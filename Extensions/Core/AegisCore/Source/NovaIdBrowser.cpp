#include "NovaIdBrowser.h"
#include "NovaIdDeviceProtocol.h"

#include <cstdlib>
#include <string_view>

#if defined(_WIN32)
#include <windows.h>
#include <objbase.h>
#include <shellapi.h>
#elif defined(__linux__) || defined(__APPLE__)
#include <cerrno>
#include <chrono>
#include <csignal>
#include <fcntl.h>
#include <spawn.h>
#include <sys/wait.h>
#include <thread>
#include <unistd.h>

#if defined(__APPLE__)
#include <crt_externs.h>
#else
extern char** environ;
#endif
#endif

namespace AegisNativeLogin {
namespace {

bool IsBrowserTarget(std::string_view url) {
    constexpr std::string_view allowed = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-.:/";
    if (url.empty() || url.size() > 2048 || url.find_first_not_of(allowed) != std::string_view::npos) return false;

    constexpr std::string_view https = "https://";
    constexpr std::string_view http = "http://";
    const bool secure = url.substr(0, https.size()) == https;
    if (!secure && url.substr(0, http.size()) != http) return false;
    const auto remainder = url.substr(secure ? https.size() : http.size());
    const auto pathOffset = remainder.find('/');
    if (pathOffset == std::string_view::npos || remainder.substr(pathOffset) != AegisLogin::DeviceApprovalPath) return false;
    const auto authority = remainder.substr(0, pathOffset);
    const auto colon = authority.find(':');
    const auto host = authority.substr(0, colon);
    if (host.empty() || (!secure && host != "127.0.0.1" && host != "localhost")) return false;
    if (colon != std::string_view::npos) {
        const auto digits = authority.substr(colon + 1);
        if (digits.empty() || digits.size() > 5 || digits.find_first_not_of("0123456789") != std::string_view::npos) return false;
        unsigned int port = 0;
        for (char digit : digits) port = port * 10 + static_cast<unsigned int>(digit - '0');
        if (port == 0 || port > 65535) return false;
    }

    return true;
}

#if defined(__linux__) || defined(__APPLE__)
bool OpenDesktopAssociation(std::string url) {
    struct SpawnActions {
        posix_spawn_file_actions_t actions;
        const bool ready = posix_spawn_file_actions_init(&actions) == 0;
        ~SpawnActions() { if (ready) posix_spawn_file_actions_destroy(&actions); }
    } spawn;
    if (!spawn.ready) return false;
    for (int fd : {STDIN_FILENO, STDOUT_FILENO, STDERR_FILENO}) {
        if (posix_spawn_file_actions_addopen(&spawn.actions, fd, "/dev/null", O_RDWR, 0) != 0) return false;
    }
#if defined(__GLIBC_PREREQ)
#if __GLIBC_PREREQ(2, 34)
    if (posix_spawn_file_actions_addclosefrom_np(&spawn.actions, STDERR_FILENO + 1) != 0) return false;
#endif
#endif

    // Keep a newly opened browser independent of the short-lived launcher.
    pid_t child = 0;
#if defined(__APPLE__)
    char executable[] = "/usr/bin/open";
    char* arguments[] = {executable, url.data(), nullptr};
    posix_spawnattr_t attributes;
    if (posix_spawnattr_init(&attributes) != 0) return false;
    const bool launched = posix_spawnattr_setflags(&attributes, POSIX_SPAWN_CLOEXEC_DEFAULT) == 0 &&
        posix_spawn(&child, executable, &spawn.actions, &attributes, arguments, *_NSGetEnviron()) == 0;
    posix_spawnattr_destroy(&attributes);
    if (!launched) return false;
#else
    char executable[] = "/usr/bin/gio";
    char command[] = "open";
    char* arguments[] = {executable, command, url.data(), nullptr};
    if (posix_spawn(&child, executable, &spawn.actions, nullptr, arguments, environ) != 0) return false;
#endif

    const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(2);
    int status = 0;
    do {
        const auto waited = waitpid(child, &status, WNOHANG);
        if (waited == child) return WIFEXITED(status) && WEXITSTATUS(status) == 0;
        if (waited < 0 && errno != EINTR) return false;
        std::this_thread::sleep_for(std::chrono::milliseconds(10));
    } while (std::chrono::steady_clock::now() < deadline);

    // A timeout owns only the launcher, even if it has started the browser.
    kill(child, SIGKILL);
    while (waitpid(child, &status, 0) < 0 && errno == EINTR) {}
    return false;
}
#endif

} // namespace

bool OpenBrowser(const std::string& approvedUrl) {
    const auto* disabled = std::getenv("CELESTIA_DISABLE_DESKTOP_SESSION");
    if (disabled && std::string_view(disabled) == "1") return false;
    if (!IsBrowserTarget(approvedUrl)) return false;

#if defined(_WIN32)
    // The URL contains only ASCII after validation.
    const std::wstring url(approvedUrl.begin(), approvedUrl.end());
    const auto apartment = CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE);
    if (FAILED(apartment) && apartment != RPC_E_CHANGED_MODE) return false;
    SHELLEXECUTEINFOW launch{};
    launch.cbSize = sizeof(launch);
    launch.fMask = SEE_MASK_NOASYNC | SEE_MASK_FLAG_NO_UI;
    launch.lpVerb = L"open";
    launch.lpFile = url.c_str();
    launch.nShow = SW_SHOWNORMAL;
    const auto opened = ShellExecuteExW(&launch) != FALSE;
    if (SUCCEEDED(apartment)) CoUninitialize();
    return opened;
#elif defined(__linux__) || defined(__APPLE__)
    return OpenDesktopAssociation(approvedUrl);
#else
    return false;
#endif
}

} // namespace AegisNativeLogin
