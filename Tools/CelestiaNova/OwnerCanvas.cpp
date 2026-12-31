#include "Utils/CanvasTerminal.h"
#include <fcntl.h>
#include <cstdlib>
#include <poll.h>
#include <chrono>
#include <sys/resource.h>
#include <sys/stat.h>
#include <unistd.h>
#include <iostream>
#include <string>

using Json = nlohmann::json;

int main(int argc, char** argv) try {
    // Fixed markers only. The wizard captures stderr and filters it again.
    const bool resident = std::getenv("CELESTIA_RESIDENT_IMPORT") != nullptr;
    auto mark = [resident](const char* event) {
        if (resident) std::cerr << "nova-askpass:" << event << '\n';
    };
    // Answers only go to the private pipe created by OpenSSH or the launcher.
    struct stat info{};
    if (argc != 2 || fstat(STDOUT_FILENO, &info) || !S_ISFIFO(info.st_mode)) { mark("invalid-output"); return 10; }
    const rlimit limit{0, 0};
    if (setrlimit(RLIMIT_CORE, &limit)) { mark("core-limit"); return 11; }
    const std::string prompt(argv[1]);
    const auto german = [] {
        const auto* lang = std::getenv("CELESTIA_UI_LANGUAGE");
        return lang && std::string(lang) == "de";
    }();
    // OpenSSH invokes this helper only after verifying the pinned host key.
    const char* account = std::getenv("CELESTIA_BOOTSTRAP_ACCOUNT");
    const bool serverLogin = account != nullptr;
    if (serverLogin) {
        const std::string target(account);
        const auto at = target.find('@');
        if (at == std::string::npos || std::getenv("SSH_ASKPASS_PROMPT")) return 1;
        // OpenSSH versions use either HostKeyAlias or the destination.
        if (prompt != target + "'s password: " &&
            prompt != target.substr(0, at) + "@celestia-bootstrap's password: ") return 1;
    }
    const bool pivPin = prompt == "--piv-pin";
    const bool importPin = prompt == "--import-pin";
    const bool busy = prompt == "--busy";
    const bool form = prompt == "--form" || busy;
    Json model;
    if (form) {
        std::string request;
        if (busy) {
            // Keep subsequent status frames on the pipe across the tty switch.
            char ch;
            while (true) {
                if (read(STDIN_FILENO, &ch, 1) != 1 || request.size() > 65536) return 1;
                if (ch == '\n') break;
                request += ch;
            }
        } else if (!std::getline(std::cin, request)) return 1;
        model = Json::parse(request);
    } else {
        const bool pin = importPin || prompt.find("Enter PIN for ") == 0;
        // Only a resident-key import may consume the single pre-authorized answer.
        // Never reuse it for a passphrase or for a second PIN attempt.
        if (!importPin && pin && resident) {
            if (prompt.rfind("Enter PIN for authenticator", 0) != 0) { mark("unsupported-pin-prompt"); return 1; }
            if (fstat(STDIN_FILENO, &info) || !S_ISFIFO(info.st_mode)) { mark("missing-input-pipe"); return 1; }
            std::string answer;
            if (!std::getline(std::cin, answer) || answer.empty() || answer.size() > 63) { mark("no-answer"); return 1; }
            answer += '\n';
            const bool sent = write(STDOUT_FILENO, answer.data(), answer.size()) == static_cast<ssize_t>(answer.size());
            mark(sent ? "delivered" : "write-failed");
            return sent ? 0 : 1;
        }
        const bool repeat = prompt.find("Enter same passphrase again") == 0;
        if (!serverLogin && !pivPin && !pin && !repeat && prompt.find("Enter passphrase") != 0) { mark("unknown-prompt"); return 1; }
        if (!pin) mark("passphrase-requested");
        model = {{"kind","form"}, {"title",pin ? (german ? "YubiKey · FIDO2-PIN" : "YubiKey · FIDO2 PIN") : "OpenSSH · Passphrase"},
            {"subtitle", german ? "OpenSSH  /  SSH-Sicherheitsschlüssel" : "OpenSSH  /  SSH security key"},
            {"notice",!german ? (pin ? "Enter the FIDO2 PIN for your YubiKey. PIV (Smartcard) and OpenPGP use different PINs. Touch the key when it flashes. If unsure, cancel."
                           : "Enter the passphrase for the local SSH key file. The FIDO2 PIN has its own prompt.") : pin ? "Gib die FIDO2-PIN des YubiKeys ein. PIV (Smartcard) und OpenPGP haben eigene PINs. Berühre den Key, wenn er blinkt. Bei Unsicherheit abbrechen."
                          : "Passphrase der lokalen SSH-Schlüsseldatei. Die FIDO2-PIN gehört in eine separate Abfrage."},
            {"items",Json::array({{{"id","answer"},{"type","input"},{"secret",true},{"submit",true},
                {"label",!german ? (pin ? "FIDO2 PIN" : repeat ? "Repeat passphrase" : "SSH passphrase") : pin ? "FIDO2-PIN" : repeat ? "Passphrase wiederholen" : "SSH-Passphrase"}},
                {{"id","send"},{"label",german ? "An OpenSSH senden" : "Send to OpenSSH"}},{{"id","cancel"},{"label",german ? "Abbrechen" : "Cancel"}}})}};
    }
    if (serverLogin) {
        model["title"] = german ? "Server · Erste Anmeldung" : "Server · Initial sign-in";
        model["subtitle"] = std::string("SSH  /  ") + account;
        model["notice"] = german
            ? "SSH-Hostschlüssel geprüft. Das Serverpasswort geht einmalig an OpenSSH und wird nicht gespeichert. Keine YubiKey-PIN eingeben."
            : "SSH host key verified. This server password goes directly to OpenSSH and is never saved. Do not enter your YubiKey PIN.";
        model["items"][0]["label"] = german ? "Serverpasswort" : "Server password";
    }
    if (pivPin) {
        model["title"] = "YubiKey · PIV 9a";
        model["notice"] = german
            ? "PIV-Smartcard-PIN für die Anmeldung eingeben. FIDO2 und OpenPGP haben eigene PINs. Bei blinkendem Schlüssel die Kontaktfläche berühren. Bei Unsicherheit abbrechen."
            : "Enter the PIV smart card PIN. FIDO2 and OpenPGP have separate PINs. Touch the key if it flashes. Cancel if unsure.";
        model["items"][0]["label"] = german ? "PIV-Smartcard-PIN" : "PIV smart card PIN";
    }
    if (german) model["language"] = "de";
    const int output = dup(STDOUT_FILENO);
    const int done = busy ? dup(STDIN_FILENO) : -1;
    // Wizard helpers inherit the terminal on stderr even without a controlling
    // terminal. Only OpenSSH askpass callbacks need to discover /dev/tty.
    const char* device = (form || importPin || pivPin || serverLogin) ? ttyname(STDERR_FILENO) : "/dev/tty";
    const int tty = device ? open(device, O_RDWR | O_NOCTTY) : -1;
    if (output < 0 || !isatty(tty) || dup2(tty, STDIN_FILENO) < 0 || dup2(tty, STDOUT_FILENO) < 0) return 12;
    if (busy) {
        if (done < 0) return 1;
        // The launcher closes its pipe when the operation finishes. No logs
        // or credentials enter the status panel.
        const auto start = std::chrono::steady_clock::now();
        auto label = model.value("notice", "");
        std::string pending;
        const bool terminal = model.value("terminal", false);
        Json progress = Json::object();
        Core::RunCanvas(model, [&](const Json&) -> Json {
            pollfd channel{done, POLLIN, 0};
            while (poll(&channel, 1, 0) > 0) {
                char bytes[4096];
                const auto n = read(done, bytes, sizeof(bytes));
                if (n <= 0 || !terminal) return {{"exit", "done"}};
                pending.append(bytes, n);
                if (pending.size() > 65536) return {{"exit", "done"}};
                for (auto end = pending.find('\n'); end != std::string::npos; end = pending.find('\n')) {
                    const auto frame = Json::parse(pending.substr(0, end));
                    pending.erase(0, end + 1);
                    label = frame.at("notice").get<std::string>();
                    progress["subtitle"] = frame.at("subtitle");
                    progress["percent"] = frame.at("percent");
                }
            }
            const auto ms = std::chrono::duration_cast<std::chrono::milliseconds>(
                std::chrono::steady_clock::now() - start).count();
            if (terminal) {
                progress["notice"] = label;
                progress["stats"] = std::to_string(ms/1000) + " s";
                return progress;
            }
            return {{"notice", label + "\n\n" + std::string(1, "|/-\\"[(ms/150)%4]) +
                    (german ? "  Aktiv · " : "  Active · ") + std::to_string(ms/1000) + " s"}};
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
        if (reply["id"] != "answer" && reply["id"] != "send") return (pivPin || importPin) ? 2 : 1;
        line = reply.at("values").at("answer").get<std::string>();
        if (serverLogin && (line.empty() || line.size() > 1023 || line.find('\0') != std::string::npos)) return 13;
        if (importPin && (line.empty() || line.size() > 63)) return 13;
        if (pivPin && (line.size() < 6 || line.size() > 8 || line.find('\0') != std::string::npos)) return 13;
        if (line.find_first_of("\r\n") != std::string::npos) return 13;
    }
    line += '\n';
    return write(output, line.data(), line.size()) == static_cast<ssize_t>(line.size()) ? 0 : 14;
} catch (...) {
    return 15;
}
