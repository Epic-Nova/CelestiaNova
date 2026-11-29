#include <curl/curl.h>
#include <json.hpp>
#include "AuthHealthSnapshot.h"
#include <arpa/inet.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/resource.h>
#include <sys/select.h>
#include <fcntl.h>
#include <unistd.h>
#include <signal.h>
#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cctype>
#include <cstdlib>
#include <ctime>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <map>
#include <mutex>
#include <optional>
#include <set>
#include <sstream>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

using Json = nlohmann::json;
using Steady = std::chrono::steady_clock;
static std::atomic<bool> StopRequested{false};
static_assert(std::atomic<bool>::is_always_lock_free, "Shutdown signal flag must be lock-free.");
static void SignalStop(int) { StopRequested.store(true, std::memory_order_relaxed); }

static std::string Now() {
    const auto timestamp = std::time(nullptr);
    std::tm utc{}; gmtime_r(&timestamp, &utc);
    std::ostringstream output; output << std::put_time(&utc, "%Y-%m-%dT%H:%M:%SZ"); return output.str();
}
static bool HeaderSafe(const std::string& value) {
    return !value.empty() && value.size() <= 8192 && value.find_first_of("\r\n") == std::string::npos && value.find('\0') == std::string::npos;
}
static std::string ReadJsonFile(const std::string& path, bool privateFile) {
    const int descriptor = open(path.c_str(), O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (descriptor < 0) throw std::runtime_error("configuration_invalid");
    struct stat info{};
    if (fstat(descriptor, &info) != 0 || !S_ISREG(info.st_mode) || info.st_size <= 0 || info.st_size > 16384 ||
        (privateFile && ((info.st_mode & 0077) != 0 || (info.st_uid != geteuid() && info.st_uid != 0)))) {
        close(descriptor); throw std::runtime_error("configuration_invalid");
    }
    std::string result; char buffer[4096]; ssize_t count;
    while ((count = read(descriptor, buffer, sizeof(buffer))) > 0) {
        result.append(buffer, static_cast<std::size_t>(count));
        if (result.size() > 16384) break;
    }
    close(descriptor);
    if (count < 0 || result.size() > 16384) throw std::runtime_error("configuration_invalid");
    return result;
}
struct Config {
    std::string instance, audience, displayName, listenHost, authBase, credentialFile, supervisorSocket, publicEndpoint;
    std::string clientId, clientSecret;
    std::string statusFeedUrl, reporterToken;
    bool healthReporter = false;
    int port = 9180;
    bool localMode = false;
    std::vector<std::string> programs;
};
static Config LoadConfig(const std::string& path) {
    const auto input = Json::parse(ReadJsonFile(path, false));
    Config config;
    config.instance = input.at("instance_id").get<std::string>();
    if (config.instance != "auth-api-local" && config.instance != "novaverse-local") throw std::runtime_error("configuration_invalid");
    config.audience = "celestianova.instance." + config.instance;
    config.displayName = input.value("display_name", config.instance);
    config.listenHost = input.value("listen_host", "0.0.0.0");
    config.port = input.value("port", 9180);
    config.authBase = input.at("auth_api_base").get<std::string>();
    config.credentialFile = input.at("credential_file").get<std::string>();
    config.supervisorSocket = input.at("supervisor_socket").get<std::string>();
    config.localMode = input.value("local_mode", false);
    config.publicEndpoint = config.instance == "auth-api-local" ? "http://127.0.0.1:9181" : "http://127.0.0.1:9182";
    if (input.value("public_endpoint", config.publicEndpoint) != config.publicEndpoint || config.port < 1 || config.port > 65535 ||
        (config.listenHost != "0.0.0.0" && config.listenHost != "127.0.0.1") || config.displayName.empty() || config.displayName.size() > 80 ||
        !HeaderSafe(config.displayName) || config.credentialFile.empty() || config.credentialFile.front() != '/' ||
        config.supervisorSocket.empty() || config.supervisorSocket.front() != '/') throw std::runtime_error("configuration_invalid");
    config.programs = input.value("managed_programs", std::vector<std::string>{});
    if (config.programs.size() > 2) throw std::runtime_error("configuration_invalid");
    for (const auto& program : config.programs) if (program != "php" && program != "authentication-mail-worker") throw std::runtime_error("configuration_invalid");
    CURLU* url = curl_url();
    if (!url || curl_url_set(url, CURLUPART_URL, config.authBase.c_str(), 0) != CURLUE_OK) {
        if (url) { curl_url_cleanup(url); }
        throw std::runtime_error("configuration_invalid");
    }
    char *scheme = nullptr, *host = nullptr, *resource = nullptr, *user = nullptr, *query = nullptr;
    curl_url_get(url, CURLUPART_SCHEME, &scheme, 0); curl_url_get(url, CURLUPART_HOST, &host, 0);
    curl_url_get(url, CURLUPART_PATH, &resource, 0); curl_url_get(url, CURLUPART_USER, &user, 0); curl_url_get(url, CURLUPART_QUERY, &query, 0);
    const bool localHost = host && (std::string(host) == "celestia-auth-api" || std::string(host) == "127.0.0.1" || std::string(host) == "localhost" || std::string(host) == "[::1]");
    const bool valid = scheme && host && !user && !query && (!resource || std::string(resource) == "/") &&
        (std::string(scheme) == "https" || std::string(scheme) == "http") &&
        (config.localMode ? localHost : std::string(scheme) == "https");
    curl_free(scheme); curl_free(host); curl_free(resource); curl_free(user); curl_free(query); curl_url_cleanup(url);
    if (!valid) throw std::runtime_error("configuration_invalid");
    while (!config.authBase.empty() && config.authBase.back() == '/') config.authBase.pop_back();
    const auto credential = Json::parse(ReadJsonFile(config.credentialFile, true));
    if (credential.at("instance_id") != config.instance || credential.at("audience") != config.audience) throw std::runtime_error("configuration_invalid");
    config.clientId = credential.at("client_id").get<std::string>(); config.clientSecret = credential.at("client_secret").get<std::string>();
    if (!HeaderSafe(config.clientId) || !HeaderSafe(config.clientSecret) || config.clientId.size() != 36 || config.clientSecret.size() > 1024) throw std::runtime_error("configuration_invalid");
    if (input.contains("health_reporter")) {
        const auto& reporter = input.at("health_reporter");
        config.healthReporter = reporter.value("enabled", false);
        if (config.healthReporter) {
            if (config.instance != "auth-api-local" || !config.localMode) throw std::runtime_error("configuration_invalid");
            config.statusFeedUrl = reporter.at("status_feed_url").get<std::string>();
            const std::string suffix = "/api/status/health-report";
            if (config.statusFeedUrl.size() <= suffix.size() || config.statusFeedUrl.substr(config.statusFeedUrl.size() - suffix.size()) != suffix) throw std::runtime_error("configuration_invalid");
            const auto base = config.statusFeedUrl.substr(0, config.statusFeedUrl.size() - suffix.size());
            if (base != "http://celestia-novaverse" && !AuthenticationHealth::IsLocalBase(base)) throw std::runtime_error("configuration_invalid");
            const auto credentialPath = reporter.at("status_credential_file").get<std::string>();
            if (credentialPath.empty() || credentialPath.front() != '/') throw std::runtime_error("configuration_invalid");
            config.reporterToken = Json::parse(ReadJsonFile(credentialPath, true)).at("reporter_token").get<std::string>();
            if (!HeaderSafe(config.reporterToken) || config.reporterToken.size() < 16 || config.reporterToken.size() > 1024) throw std::runtime_error("configuration_invalid");
        }
    }
    return config;
}
struct HttpResult { bool transport = false; long status = 0; std::string body; };
struct BodySink { std::string& body; std::size_t limit; };
static std::size_t CollectBody(char* bytes, std::size_t size, std::size_t count, void* destination) {
    auto& sink = *static_cast<BodySink*>(destination);
    auto& body = sink.body;
    const auto length = size * count;
    if (length > sink.limit || body.size() > sink.limit - length) return 0;
    body.append(bytes, length); return length;
}
static int AbortTransfer(void*, curl_off_t, curl_off_t, curl_off_t, curl_off_t) { return StopRequested ? 1 : 0; }
static HttpResult Request(const std::string& url, const std::string& body, const std::vector<std::string>& headers,
    long timeout = 3000, const std::string& socket = {}, const Config* basic = nullptr, bool abortOnStop = true,
    bool get = false, std::size_t responseLimit = 16384) {
    HttpResult result;
    CURL* curl = curl_easy_init(); if (!curl) return result;
    curl_slist* list = nullptr; for (const auto& header : headers) list = curl_slist_append(list, header.c_str());
    curl_easy_setopt(curl, CURLOPT_URL, url.c_str()); curl_easy_setopt(curl, CURLOPT_HTTPHEADER, list);
    if (get) { curl_easy_setopt(curl, CURLOPT_HTTPGET, 1L); }
    else {
        curl_easy_setopt(curl, CURLOPT_POST, 1L); curl_easy_setopt(curl, CURLOPT_POSTFIELDS, body.data());
        curl_easy_setopt(curl, CURLOPT_POSTFIELDSIZE_LARGE, static_cast<curl_off_t>(body.size()));
    }
    curl_easy_setopt(curl, CURLOPT_CONNECTTIMEOUT_MS, 1000L); curl_easy_setopt(curl, CURLOPT_TIMEOUT_MS, timeout);
    curl_easy_setopt(curl, CURLOPT_FOLLOWLOCATION, 0L); curl_easy_setopt(curl, CURLOPT_NOSIGNAL, 1L);
    curl_easy_setopt(curl, CURLOPT_NOPROXY, "*"); curl_easy_setopt(curl, CURLOPT_SSL_VERIFYPEER, 1L); curl_easy_setopt(curl, CURLOPT_SSL_VERIFYHOST, 2L);
#if LIBCURL_VERSION_NUM >= 0x075500
    curl_easy_setopt(curl, CURLOPT_PROTOCOLS_STR, "http,https");
#else
    curl_easy_setopt(curl, CURLOPT_PROTOCOLS, CURLPROTO_HTTP | CURLPROTO_HTTPS);
#endif
    BodySink sink{result.body, std::min<std::size_t>(responseLimit, 65536)};
    curl_easy_setopt(curl, CURLOPT_WRITEFUNCTION, CollectBody); curl_easy_setopt(curl, CURLOPT_WRITEDATA, &sink);
    if (!socket.empty()) curl_easy_setopt(curl, CURLOPT_UNIX_SOCKET_PATH, socket.c_str());
    if (basic) {
        curl_easy_setopt(curl, CURLOPT_HTTPAUTH, CURLAUTH_BASIC); curl_easy_setopt(curl, CURLOPT_USERNAME, basic->clientId.c_str());
        curl_easy_setopt(curl, CURLOPT_PASSWORD, basic->clientSecret.c_str());
    }
    if (abortOnStop) { curl_easy_setopt(curl, CURLOPT_NOPROGRESS, 0L); curl_easy_setopt(curl, CURLOPT_XFERINFOFUNCTION, AbortTransfer); }
    result.transport = curl_easy_perform(curl) == CURLE_OK;
    curl_easy_getinfo(curl, CURLINFO_RESPONSE_CODE, &result.status);
    curl_slist_free_all(list); curl_easy_cleanup(curl); return result;
}
static std::optional<std::string> XmlTag(const std::string& text, const std::string& name) {
    const auto opening = text.find("<" + name + ">"); if (opening == std::string::npos) return std::nullopt;
    const auto start = opening + name.size() + 2; const auto end = text.find("</" + name + ">", start);
    if (end == std::string::npos) { return std::nullopt; }
    return text.substr(start, end - start);
}
static std::optional<long long> Number(const std::string& value) {
    if (value.empty() || value.size() > 16 || !std::all_of(value.begin(), value.end(), [](char c) { return c >= '0' && c <= '9'; })) return std::nullopt;
    try { return std::stoll(value); } catch (...) { return std::nullopt; }
}
struct ProcessInfo { std::string name, state = "UNKNOWN"; long long pid = 0, uptime = 0; bool valid = false; };
class Supervisor {
public:
    explicit Supervisor(std::string path) : Path_(std::move(path)) {}
    HttpResult Call(const std::string& method, const std::string& program, bool control = false, bool wait = true, bool recovery = false) const {
        struct stat info{}; if (lstat(Path_.c_str(), &info) != 0 || !S_ISSOCK(info.st_mode)) return {};
        const auto xml = "<?xml version=\"1.0\"?><methodCall><methodName>supervisor." + method +
            "</methodName><params><param><value><string>" + program + "</string></value></param>" +
            (control ? std::string("<param><value><boolean>") + (wait ? "1" : "0") + "</boolean></value></param>" : "") + "</params></methodCall>";
        return Request("http://localhost/RPC2", xml, {"Content-Type: text/xml"}, control && wait ? 5000 : 1000, Path_, nullptr, !control && !recovery);
    }
    ProcessInfo Info(const std::string& program, bool recovery = false) const {
        ProcessInfo result; result.name = program; const auto reply = Call("getProcessInfo", program, false, true, recovery);
        if (!reply.transport || reply.status != 200 || reply.body.find("<!") != std::string::npos || reply.body.find("<fault>") != std::string::npos) return result;
        std::map<std::string, std::string> fields; std::size_t position = 0;
        while ((position = reply.body.find("<member>", position)) != std::string::npos) {
            const auto end = reply.body.find("</member>", position); if (end == std::string::npos) return result;
            const auto member = reply.body.substr(position, end - position); position = end + 9;
            const auto name = XmlTag(member, "name"); if (!name || (*name != "name" && *name != "statename" && *name != "state" && *name != "pid" && *name != "start" && *name != "now")) continue;
            for (const auto* type : {"string", "int", "i4"}) if (const auto value = XmlTag(member, type)) { fields[*name] = *value; break; }
        }
        const auto pid = Number(fields["pid"]), start = Number(fields["start"]), now = Number(fields["now"]), state = Number(fields["state"]);
        static const std::set<std::string> states{"STOPPED", "STARTING", "RUNNING", "BACKOFF", "STOPPING", "EXITED", "FATAL", "UNKNOWN"};
        if (fields["name"] != program || !pid || !start || !now || !state || *start > *now ||
            std::llabs(std::time(nullptr) - *now) > 10 || !states.count(fields["statename"])) return result;
        result.valid = true; result.state = fields["statename"]; result.pid = *pid;
        if (result.state == "RUNNING" && (*state != 20 || result.pid == 0)) { result.valid = false; result.state = "UNKNOWN"; }
        result.uptime = result.state == "RUNNING" ? *now - *start : 0; return result;
    }
    bool Restart(const std::string& program) const {
        const auto deadline = Steady::now() + std::chrono::seconds(60);
        const auto before = Info(program, true);
        if (!before.valid || before.state == "STARTING" || before.state == "UNKNOWN") return false;
        // Nonblocking control requests do not abandon a long Supervisor stop
        // grace period when the HTTP response is lost or reaches its timeout.
        if (before.state == "RUNNING") Call("stopProcess", program, true, false, true);
        bool startRequested = false;
        auto nextStart = Steady::now();
        while (Steady::now() < deadline) {
            const auto current = Info(program, true);
            if (current.valid && current.state == "RUNNING") {
                if ((before.state == "RUNNING" && current.pid != before.pid) ||
                    (before.state != "RUNNING" && startRequested)) return true;
            } else if (current.valid && (current.state == "STOPPED" || current.state == "EXITED" || current.state == "FATAL") &&
                       Steady::now() >= nextStart) {
                Call("startProcess", program, true, false, true);
                startRequested = true;
                nextStart = Steady::now() + std::chrono::seconds(1);
            }
            std::this_thread::sleep_for(std::chrono::milliseconds(100));
        }
        // Always attempt restoration, including during agent shutdown. The
        // caller must retain this independent agent for at least 65 seconds.
        Call("startProcess", program, true, false, true);
        return false;
    }
private: std::string Path_;
};
struct Incoming { std::string method, path, body; std::map<std::string, std::string> headers; };
static int WaitSocket(int socket, bool write, const Steady::time_point& deadline) {
    if (Steady::now() >= deadline || StopRequested) return 0;
    fd_set ready; FD_ZERO(&ready); FD_SET(socket, &ready); timeval timeout{0, 100000};
    return select(socket + 1, write ? nullptr : &ready, write ? &ready : nullptr, nullptr, &timeout);
}
static bool Receive(int socket, Incoming& request) {
    std::string data; const auto deadline = Steady::now() + std::chrono::seconds(2);
    std::size_t headerEnd = std::string::npos, length = 0;
    while (!StopRequested && Steady::now() < deadline && data.size() < 10240) {
        if (WaitSocket(socket, false, deadline) <= 0) continue;
        char buffer[1024]; const auto count = recv(socket, buffer, sizeof(buffer), MSG_DONTWAIT);
        if (count <= 0) { return false; }
        data.append(buffer, static_cast<std::size_t>(count));
        if (headerEnd == std::string::npos && (headerEnd = data.find("\r\n\r\n")) != std::string::npos) {
            if (headerEnd > 8192) return false;
            std::istringstream input(data.substr(0, headerEnd)); std::string line, version;
            if (!std::getline(input, line) || line.size() > 2048) return false;
            std::istringstream start(line); if (!(start >> request.method >> request.path >> version) || (version != "HTTP/1.1" && version != "HTTP/1.0")) return false;
            int fields = 0;
            while (std::getline(input, line)) {
                if (!line.empty() && line.back() == '\r') line.pop_back();
                const auto colon = line.find(':'); if (colon == std::string::npos || ++fields > 40) return false;
                auto name = line.substr(0, colon); std::transform(name.begin(), name.end(), name.begin(), [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
                auto value = line.substr(colon + 1); const auto first = value.find_first_not_of(" \t"); value = first == std::string::npos ? "" : value.substr(first);
                if (request.headers.count(name) || name.empty() || value.find('\0') != std::string::npos) return false;
                request.headers[name] = value;
            }
            if (request.headers.count("transfer-encoding")) return false;
            if (request.headers.count("content-length")) { const auto parsed = Number(request.headers["content-length"]); if (!parsed || *parsed > 2048) return false; length = static_cast<std::size_t>(*parsed); }
            headerEnd += 4;
        }
        if (headerEnd != std::string::npos && data.size() >= headerEnd + length) {
            if (data.size() != headerEnd + length) return false;
            request.body = data.substr(headerEnd, length); return true;
        }
        if (headerEnd == std::string::npos && data.size() > 8192) return false;
    }
    return false;
}
static void Reply(int socket, int status, const Json& body) {
    const auto text = body.dump();
    const std::string reason = status == 200 ? "OK" : status == 202 ? "Accepted" : status == 400 ? "Bad Request" : status == 401 ? "Unauthorized" : status == 403 ? "Forbidden" : status == 404 ? "Not Found" : status == 405 ? "Method Not Allowed" : status == 409 ? "Conflict" : "Service Unavailable";
    const auto response = "HTTP/1.1 " + std::to_string(status) + " " + reason + "\r\nContent-Type: application/json\r\nCache-Control: private, no-store\r\nX-Content-Type-Options: nosniff\r\nConnection: close\r\nContent-Length: " + std::to_string(text.size()) + "\r\n\r\n" + text;
    std::size_t sent = 0; const auto deadline = Steady::now() + std::chrono::seconds(2);
    while (sent < response.size() && Steady::now() < deadline) {
        if (WaitSocket(socket, true, deadline) <= 0) continue;
        const auto count = send(socket, response.data() + sent, response.size() - sent, MSG_NOSIGNAL | MSG_DONTWAIT);
        if (count <= 0) { break; }
        sent += static_cast<std::size_t>(count);
    }
}

class Agent {
public:
    explicit Agent(Config config) : Config_(std::move(config)), Supervisor_(Config_.supervisorSocket), Started_(Steady::now()) {}
    ~Agent() { Stop(); }
    void Start() {
        Actions_ = std::thread([this] { ActionLoop(); });
        Heartbeats_ = std::thread([this] { HeartbeatLoop(); });
        if (Config_.healthReporter) HealthReports_ = std::thread([this] { HealthReportLoop(); });
    }
    void Stop() {
        { std::lock_guard<std::mutex> lock(Mutex_); Stopping_ = true; Changed_.notify_all(); }
        if (Actions_.joinable()) { Actions_.join(); }
        if (Heartbeats_.joinable()) { Heartbeats_.join(); }
        if (HealthReports_.joinable()) { HealthReports_.join(); }
    }
    int Authorize(const Incoming& incoming, const std::string& action) const {
        const auto authorization = incoming.headers.find("authorization");
        if (authorization == incoming.headers.end() || authorization->second.rfind("Bearer ", 0) != 0 || !HeaderSafe(authorization->second)) return 401;
        const auto response = Request(Config_.authBase + "/api/v1/celestia-instances/authorize-remote",
            Json{{"instance_id", Config_.instance}, {"action", action}}.dump(),
            {"Accept: application/json", "Content-Type: application/json", "Authorization: " + authorization->second,
             "X-Celestia-Client-Id: " + Config_.clientId, "X-Celestia-Client-Secret: " + Config_.clientSecret});
        if (!response.transport) return 503;
        if (response.status == 403) return 403;
        if (response.status == 401) {
            try { if (Json::parse(response.body).value("error", "") == "invalid_client") return 503; } catch (...) {}
            return 401;
        }
        if (response.status != 200) return 503;
        try {
            const auto data = Json::parse(response.body);
            const auto scope = action == "restart" ? "celestia.remote.restart" : "celestia.remote.read";
            if (!data.value("active", false) || data.value("instance_id", "") != Config_.instance || data.value("action", "") != action ||
                data.value("aud", "") != Config_.audience || data.value("scope", "") != scope || !data.contains("exp") || !data.at("exp").is_number_integer()) return 403;
            if (data.at("exp").get<long long>() <= std::time(nullptr)) return 401;
            return 200;
        } catch (...) { return 503; }
    }
    std::vector<ProcessInfo> Processes() const {
        std::vector<ProcessInfo> processes; for (const auto& name : Config_.programs) processes.push_back(Supervisor_.Info(name)); return processes;
    }
    Json Identity(const std::vector<ProcessInfo>& processes) const {
        Json actions = Json::array();
        for (const auto& process : processes) if (process.valid) actions.push_back({{"id", process.name == "php" ? "restart-php" : "restart-authentication-mail-worker"}, {"scope", "celestia.remote.restart"}, {"program", process.name}});
        Json capabilities = {"instance.read", "status.read", "metrics.read", "agent.logs.read", "progress.read"};
        if (!actions.empty()) capabilities.push_back("process.restart");
        Json result = {{"schema_version", 1}, {"service", "celestianova-agent"}, {"instance_id", Config_.instance}, {"audience", Config_.audience},
            {"display_name", Config_.displayName}, {"platform", "linux"}, {"capabilities", capabilities}, {"allowed_actions", actions}, {"measured_at", Now()}};
        { std::lock_guard<std::mutex> lock(Mutex_); result["health_reporter"] = Reporter_; result["auth_health"] = AuthenticationHealth::WithFreshness(Health_); }
        return result;
    }
    Json Status(const std::vector<ProcessInfo>& processes) const {
        auto result = Identity(processes); bool healthy = !processes.empty(); Json list = Json::array();
        for (const auto& process : processes) { healthy = healthy && process.valid && process.state == "RUNNING"; list.push_back({{"name", process.name}, {"state", process.state}, {"pid", process.pid}, {"uptime_seconds", process.uptime}}); }
        long long rss = 0; std::ifstream input("/proc/self/status"); std::string line;
        while (std::getline(input, line)) if (line.rfind("VmRSS:", 0) == 0) { std::istringstream value(line.substr(6)); value >> rss; }
        result["status"] = healthy ? "healthy" : "degraded"; result["processes"] = list;
        result["metrics"] = {{"agent_uptime_seconds", std::chrono::duration_cast<std::chrono::seconds>(Steady::now() - Started_).count()}, {"agent_rss_kib", rss}};
        std::lock_guard<std::mutex> lock(Mutex_); result["registration"] = Registration_; result["last_action"] = LastAction_; return result;
    }
    bool QueueAction(const std::string& id, const std::string& program) {
        std::lock_guard<std::mutex> lock(Mutex_);
        if (Stopping_ || !Pending_.empty() || (LastAction_.is_object() && LastAction_.value("state", "") == "running")) return false;
        Pending_ = program; LastAction_ = {{"id", id}, {"state", "queued"}, {"code", "queued"}, {"requested_at", Now()}, {"completed_at", nullptr}};
        Audit_.push_back({{"measured_at", Now()}, {"action_id", id}, {"state", "queued"}, {"code", "queued"}}); TrimAudit(); Changed_.notify_all(); return true;
    }
    std::pair<int, Json> Handle(const Incoming& request) {
        const bool action = request.method == "POST" && request.path.rfind("/api/v1/actions/", 0) == 0;
        const bool read = request.method == "GET" && (request.path == "/api/v1/instance" || request.path == "/api/v1/capabilities" || request.path == "/api/v1/status" || request.path == "/api/v1/progress" || request.path == "/api/v1/logs");
        if (!action && !read) return {request.method == "GET" || request.method == "POST" ? 404 : 405, {{"error", "not_found"}}};
        std::string program, id;
        if (action) {
            id = request.path.substr(std::string("/api/v1/actions/").size());
            if (id == "restart-php") program = "php";
            else if (id == "restart-authentication-mail-worker") program = "authentication-mail-worker";
            if (program.empty() || std::find(Config_.programs.begin(), Config_.programs.end(), program) == Config_.programs.end()) return {404, {{"error", "action_unavailable"}}};
        }
        const auto authorized = Authorize(request, action ? "restart" : "read");
        if (authorized != 200) return {authorized, {{"error", authorized == 503 ? "authorization_unavailable" : authorized == 401 ? "unauthorized" : "forbidden"}}};
        if (action) {
            try { if (!request.body.empty() && (!Json::parse(request.body).is_object() || !Json::parse(request.body).empty())) return {400, {{"error", "invalid_action_payload"}}}; }
            catch (...) { return {400, {{"error", "invalid_action_payload"}}}; }
            if (!Supervisor_.Info(program).valid) return {503, {{"error", "supervisor_unavailable"}}};
            if (!QueueAction(id, program)) return {409, {{"error", "action_in_progress"}}};
            return {202, {{"instance_id", Config_.instance}, {"action_id", id}, {"state", "queued"}}};
        }
        if (!request.body.empty()) return {400, {{"error", "invalid_request"}}};
        if (request.path == "/api/v1/progress") { std::lock_guard<std::mutex> lock(Mutex_); return {200, {{"instance_id", Config_.instance}, {"last_action", LastAction_}, {"measured_at", Now()}}}; }
        if (request.path == "/api/v1/logs") { std::lock_guard<std::mutex> lock(Mutex_); return {200, {{"instance_id", Config_.instance}, {"source", "agent-audit"}, {"entries", Audit_}}}; }
        const auto processes = Processes(); return {200, request.path == "/api/v1/status" ? Status(processes) : Identity(processes)};
    }
private:
    static std::string FeedLevel(const Json& status) {
        const auto value = AuthenticationHealth::Status(status);
        return value == "healthy" ? "operational" : value == "unhealthy" ? "outage" : value == "degraded" ? "degraded" : "unknown";
    }
    void HealthReportLoop() {
        while (!StopRequested) {
            { std::lock_guard<std::mutex> lock(Mutex_); if (Stopping_) break; }
            const auto start = Steady::now();
            auto snapshot = AuthenticationHealth::EmptySnapshot("dependency_unavailable");
            bool fetched = false, published = false;
            std::string observation = "request_failed";
            try {
                const auto token = Request(Config_.authBase + "/api/v1/oauth/token",
                    "grant_type=client_credentials&scope=service.health.read&audience=celestianova",
                    {"Accept: application/json", "Content-Type: application/x-www-form-urlencoded"}, 3000, {}, &Config_);
                const auto access = token.transport && token.status == 200 ? Json::parse(token.body).value("access_token", "") : "";
                if (HeaderSafe(access)) {
                    const auto response = Request(Config_.authBase + "/api/v1/service-health", {},
                        {"Accept: application/json", "Authorization: Bearer " + access}, 10000, {}, nullptr, true, true, 65536);
                    if (response.transport && response.status == 200) {
                        const auto safe = AuthenticationHealth::Sanitize(response.body);
                        if (safe) { snapshot = AuthenticationHealth::WithFreshness(*safe); fetched = true; observation = "probe_succeeded"; }
                        else { observation = "invalid_response"; }
                    }
                }
            } catch (...) { observation = "invalid_response"; }
            const auto attemptAt = Now();
            if (!fetched) {
                snapshot["status"] = "degraded"; snapshot["measured_at"] = attemptAt;
                const auto php = Supervisor_.Info("php");
                if (php.valid && (php.state == "STOPPED" || php.state == "STOPPING" || php.state == "EXITED" || php.state == "FATAL")) {
                    snapshot["status"] = "unhealthy";
                    snapshot["components"]["runtime"] = {{"status", "unhealthy"}, {"measured_at", Now()}, {"duration_ms", nullptr}, {"observation", "probe_failed"}};
                }
            }
            Json parent = {{"reference", "auth-api"}, {"level", FeedLevel(snapshot.at("status"))},
                {"last_reported_at", snapshot.at("measured_at")}, {"sub_services", Json::array()}};
            if (!snapshot.at("duration_ms").is_null()) parent["avg_response_ms"] = snapshot.at("duration_ms");
            for (const auto* key : AuthenticationHealth::ComponentKeys) {
                const auto& component = snapshot.at("components").at(key);
                std::string reference = std::string("auth-api-") + key; std::replace(reference.begin(), reference.end(), '_', '-');
                Json child = {{"reference", reference}, {"level", FeedLevel(component.at("status"))},
                    {"last_reported_at", component.at("measured_at").is_null() ? Json(attemptAt) : component.at("measured_at")}};
                if (!component.at("duration_ms").is_null()) child["avg_response_ms"] = component.at("duration_ms");
                parent["sub_services"].push_back(child);
            }
            if (!StopRequested) {
                try {
                    const auto response = Request(Config_.statusFeedUrl, Json{{"services", Json::array({parent})}}.dump(),
                        {"Accept: application/json", "Content-Type: application/json", "X-Auth-Api-Reporter-Token: " + Config_.reporterToken},
                        5000, {}, nullptr, true, false, 65536);
                    if (response.transport && response.status == 200) {
                        const auto ack = Json::parse(response.body);
                        published = ack.is_object() && ack.value("message", "") == "Health report processed." &&
                            (!ack.contains("missing") || ack.at("missing").empty()) && ack.contains("data") && ack.at("data").is_array() &&
                            ack.at("data").size() == 1 && ack.at("data").at(0).value("reference", "") == "auth-api";
                    }
                } catch (...) {}
            }
            std::unique_lock<std::mutex> lock(Mutex_);
            Health_ = snapshot; Reporter_["enabled"] = true; Reporter_["fetch_succeeded"] = fetched;
            Reporter_["publish_succeeded"] = published; Reporter_["observation"] = observation;
            Reporter_["measured_at"] = attemptAt;
            Reporter_["latency_ms"] = std::chrono::duration_cast<std::chrono::milliseconds>(Steady::now() - start).count();
            Reporter_["last_publish_attempt_at"] = Now(); if (published) Reporter_["last_published_at"] = Now();
            Changed_.wait_until(lock, start + std::chrono::seconds(30), [this] { return Stopping_; }); if (Stopping_) break;
        }
    }
    void TrimAudit() { if (Audit_.size() > 64) Audit_.erase(Audit_.begin()); }
    void ActionLoop() {
        std::unique_lock<std::mutex> lock(Mutex_);
        while (!Stopping_) {
            Changed_.wait(lock, [this] { return Stopping_ || !Pending_.empty(); }); if (Stopping_) break;
            const auto program = Pending_; Pending_.clear(); LastAction_["state"] = "running"; lock.unlock();
            const auto succeeded = Supervisor_.Restart(program); lock.lock();
            LastAction_["state"] = succeeded ? "completed" : "failed"; LastAction_["code"] = succeeded ? "restarted" : "restart_failed"; LastAction_["completed_at"] = Now();
            Audit_.push_back({{"measured_at", Now()}, {"action_id", LastAction_["id"]}, {"state", LastAction_["state"]}, {"code", LastAction_["code"]}}); TrimAudit();
        }
    }
    void HeartbeatLoop() {
        while (!StopRequested) {
            { std::lock_guard<std::mutex> lock(Mutex_); if (Stopping_) break; }
            const auto start = Steady::now(); bool registered = false;
            const auto token = Request(Config_.authBase + "/api/v1/oauth/token", "grant_type=client_credentials&scope=mesh.registry.write&audience=" + Config_.audience,
                {"Accept: application/json", "Content-Type: application/x-www-form-urlencoded"}, 3000, {}, &Config_);
            try {
                const auto access = token.transport && token.status == 200 ? Json::parse(token.body).value("access_token", "") : "";
                if (HeaderSafe(access)) {
                    const auto processes = Processes(); bool healthy = !processes.empty(); for (const auto& process : processes) healthy = healthy && process.valid && process.state == "RUNNING";
                    Json capabilities = {"celestia.remote.read"};
                    if (!Identity(processes).at("allowed_actions").empty()) capabilities.push_back("celestia.remote.restart");
                    const auto heartbeat = Request(Config_.authBase + "/api/v1/celestia-instances/heartbeat",
                        Json{{"instance_id", Config_.instance}, {"mesh_endpoint", Config_.publicEndpoint}, {"health", healthy ? "healthy" : "degraded"},
                            {"capabilities", capabilities}, {"uptime_seconds", std::chrono::duration_cast<std::chrono::seconds>(Steady::now() - Started_).count()}}.dump(),
                        {"Accept: application/json", "Content-Type: application/json", "Authorization: Bearer " + access});
                    if (heartbeat.transport && heartbeat.status == 200) {
                        const auto acknowledgement = Json::parse(heartbeat.body);
                        registered = acknowledgement.is_object() && acknowledgement.value("status", "") == "accepted" &&
                            acknowledgement.contains("heartbeat_ttl_seconds") && acknowledgement.at("heartbeat_ttl_seconds").is_number_integer();
                        if (registered) {
                            const auto lease = acknowledgement.at("heartbeat_ttl_seconds").get<long long>();
                            registered = lease > 0 && lease <= 300;
                        }
                    }
                }
            } catch (...) {}
            std::unique_lock<std::mutex> lock(Mutex_); Registration_["status"] = registered ? "registered" : "unavailable"; Registration_["last_attempt_at"] = Now(); if (registered) Registration_["last_success_at"] = Now();
            Changed_.wait_until(lock, start + std::chrono::seconds(15), [this] { return Stopping_; }); if (Stopping_) break;
        }
    }
    Config Config_; Supervisor Supervisor_; Steady::time_point Started_;
    mutable std::mutex Mutex_; std::condition_variable Changed_; bool Stopping_ = false; std::string Pending_;
    Json LastAction_ = nullptr, Audit_ = Json::array(), Registration_ = {{"status", "not_registered"}, {"last_success_at", nullptr}};
    Json Health_ = AuthenticationHealth::EmptySnapshot();
    Json Reporter_ = {{"enabled", false}, {"source", "celestianova-container-auth-api-local"}, {"fetch_succeeded", false},
        {"publish_succeeded", false}, {"observation", "not_measured"}, {"measured_at", nullptr}, {"last_published_at", nullptr}, {"interval_seconds", 30}};
    std::thread Actions_, Heartbeats_, HealthReports_;
};

int main(int argc, char** argv) {
    if (argc == 2 && std::string(argv[1]) == "--version") { std::cout << "CelestiaAgent 0.1.0\n"; return 0; }
    if (argc != 3 || std::string(argv[1]) != "--config") { std::cerr << "usage: celestia-agent --config <metadata-file>\n"; return 2; }
    signal(SIGTERM, SignalStop); signal(SIGINT, SignalStop); signal(SIGPIPE, SIG_IGN);
    if (curl_global_init(CURL_GLOBAL_DEFAULT) != CURLE_OK) return 3;
    int listener = -1;
    try {
        const auto config = LoadConfig(argv[2]); Agent agent(config);
        listener = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0); if (listener < 0) throw std::runtime_error("listener_unavailable");
        const int reuse = 1; setsockopt(listener, SOL_SOCKET, SO_REUSEADDR, &reuse, sizeof(reuse));
        sockaddr_in address{}; address.sin_family = AF_INET; address.sin_port = htons(static_cast<unsigned short>(config.port));
        if (inet_pton(AF_INET, config.listenHost.c_str(), &address.sin_addr) != 1 || bind(listener, reinterpret_cast<sockaddr*>(&address), sizeof(address)) != 0 || listen(listener, 16) != 0) throw std::runtime_error("listener_unavailable");
        agent.Start();
        while (!StopRequested) {
            if (WaitSocket(listener, false, Steady::now() + std::chrono::milliseconds(200)) <= 0) continue;
            const int client = accept4(listener, nullptr, nullptr, SOCK_CLOEXEC); if (client < 0) continue;
            Incoming request;
            try { if (!Receive(client, request)) Reply(client, 400, {{"error", "invalid_request"}}); else { const auto response = agent.Handle(request); Reply(client, response.first, response.second); } }
            catch (...) { Reply(client, 503, {{"error", "operation_unavailable"}}); }
            close(client);
        }
        agent.Stop(); close(listener); listener = -1; curl_global_cleanup(); return 0;
    } catch (...) {
        if (listener >= 0) { close(listener); }
        curl_global_cleanup();
        std::cerr << "CelestiaAgent startup_failed\n";
        return 3;
    }
}
