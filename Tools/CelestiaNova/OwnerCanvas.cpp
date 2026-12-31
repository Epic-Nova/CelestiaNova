#include "Utils/CanvasTerminal.h"
#include <fcntl.h>
#include <poll.h>
#include <chrono>
#include <sys/resource.h>
#include <sys/stat.h>
#include <unistd.h>
#include <iostream>
#include <string>

using Json = nlohmann::json;

int main(int argc, char** argv) try {
    // Answers only go to the private pipe created by OpenSSH or the launcher.
    struct stat info{};
    if (argc != 2 || fstat(STDOUT_FILENO, &info) || !S_ISFIFO(info.st_mode)) return 1;
    const rlimit limit{0, 0};
    if (setrlimit(RLIMIT_CORE, &limit)) return 1;
    const std::string prompt(argv[1]);
    const bool busy = prompt == "--busy";
    const bool form = prompt == "--form" || busy;
    Json model;
    if (form) {
        std::string request;
        if (!std::getline(std::cin, request)) return 1;
        model = Json::parse(request);
    } else {
        const bool pin = prompt.find("Enter PIN for ") == 0;
        const bool repeat = prompt.find("Enter same passphrase again") == 0;
        if (!pin && !repeat && prompt.find("Enter passphrase") != 0) return 1;
        model = {{"kind","form"}, {"title",pin ? "YubiKey · FIDO2-PIN" : "OpenSSH · Passphrase"},
            {"subtitle","OpenSSH  /  SSH-Sicherheitsschlüssel"},
            {"notice",pin ? "Gib die FIDO2-PIN des YubiKeys ein. PIV (Smartcard) und OpenPGP haben eigene PINs. Berühre den Key, wenn er blinkt. Bei Unsicherheit abbrechen."
                          : "Passphrase der lokalen SSH-Schlüsseldatei. Die FIDO2-PIN gehört in eine separate Abfrage."},
            {"items",Json::array({{{"id","answer"},{"type","input"},{"secret",true},{"submit",true},
                {"label",pin ? "FIDO2-PIN" : repeat ? "Passphrase wiederholen" : "SSH-Passphrase"}},
                {{"id","send"},{"label","An OpenSSH senden"}},{{"id","cancel"},{"label","Abbrechen"}}})}};
    }
    const int output = dup(STDOUT_FILENO);
    const int done = busy ? dup(STDIN_FILENO) : -1;
    const char* device = form ? ttyname(STDERR_FILENO) : "/dev/tty";
    const int tty = device ? open(device, O_RDWR | O_NOCTTY) : -1;
    if (output < 0 || !isatty(tty) || dup2(tty, STDIN_FILENO) < 0 || dup2(tty, STDOUT_FILENO) < 0) return 1;
    if (busy) {
        if (done < 0) return 1;
        // The launcher closes its pipe when the operation finishes. No logs
        // or credentials enter the status panel.
        const auto start = std::chrono::steady_clock::now();
        const auto label = model.value("notice", "");
        Core::RunCanvas(model, [&](const Json&) -> Json {
            pollfd channel{done, POLLIN, 0};
            if (poll(&channel, 1, 0) != 0) return {{"exit", "done"}};
            const auto ms = std::chrono::duration_cast<std::chrono::milliseconds>(
                std::chrono::steady_clock::now() - start).count();
            return {{"notice", label + "\n\n" + std::string(1, "|/-\\"[(ms/150)%4]) +
                    "  Aktiv · " + std::to_string(ms/1000) + " s"}};
        });
        return 0;
    }
    const pid_t parent = getppid();
    auto reply = form ? Core::RunCanvas(model) : Core::RunCanvas(model, [parent](const Json&) -> Json {
        // Close a masked prompt if OpenSSH exited during the device timeout.
        if (parent == 1 || getppid() != parent) return {{"exit", "cancel"}};
        return Json::object();
    });
    std::string line;
    if (form) line = reply.dump();
    else {
        if (reply["id"] != "answer" && reply["id"] != "send") return 1;
        line = reply.at("values").at("answer").get<std::string>();
        if (line.find_first_of("\r\n") != std::string::npos) return 1;
    }
    line += '\n';
    return write(output, line.data(), line.size()) == static_cast<ssize_t>(line.size()) ? 0 : 1;
} catch (...) {
    return 1;
}
