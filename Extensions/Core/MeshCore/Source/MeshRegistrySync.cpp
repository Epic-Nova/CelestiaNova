#include "MeshRegistrySync.h"

#include <stdexcept>

#if defined(__linux__)
#include <curl/curl.h>
#include <json.hpp>

#include <fcntl.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>

#include <algorithm>
#include <atomic>
#include <charconv>
#include <chrono>
#include <condition_variable>
#include <cstdlib>
#include <filesystem>
#include <mutex>
#include <set>
#include <thread>
#include <utility>

namespace MeshCore {
namespace {

namespace fs = std::filesystem;
using Json = nlohmann::json;
using Seconds = std::uint64_t;
constexpr std::size_t MaxBytes = 256 * 1024;
constexpr Seconds MaxAge = 15;

void Require(bool ok) {
    if (!ok) throw std::runtime_error("MeshCore registry sync unavailable");
}

Seconds Now() {
    return std::chrono::duration_cast<std::chrono::seconds>(MeshRegistryClock::now().time_since_epoch()).count();
}

Seconds Positive(const Json& value) {
    Require(value.is_number_unsigned() && value != 0);
    return value.get<Seconds>();
}

bool Label(std::string_view value) {
    constexpr std::string_view valid = "abcdefghijklmnopqrstuvwxyz0123456789.-";
    return !value.empty() && value.size() <= 63 && value.front() != '.' && value.front() != '-' &&
        value.find_first_not_of(valid) == value.npos;
}

// Registry listeners bind IPv4. Accept DNS names and IPv4 literals, never
// userinfo, a path, escapes or an alternate transport from election data.
bool Origin(std::string_view url) {
    if (url.substr(0, 8) != "https://") return false;
    url.remove_prefix(8);
    const auto colon = url.find(':');
    if (colon != url.npos) {
        const auto port = url.substr(colon + 1);
        unsigned value = 0;
        const auto result = std::from_chars(port.data(), port.data() + port.size(), value);
        if (result.ec != std::errc{} || result.ptr != port.data() + port.size() || value == 0 || value > 65535)
            return false;
        url = url.substr(0, colon);
    }
    return !url.empty() && url.size() <= 253 && url.front() != '.' && url.back() != '.' &&
        url.find("..") == url.npos &&
        url.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-") == url.npos;
}

struct File {
    explicit File(int fd) : fd(fd) { Require(fd >= 0); }
    File(const File&) = delete;
    File& operator=(const File&) = delete;
    ~File() { ::close(fd); }
    int fd;
};

void PrivateDirectory(const fs::path& path) {
    struct stat st{};
    Require(path.is_absolute() && fs::canonical(path) == path && ::lstat(path.c_str(), &st) == 0 &&
        S_ISDIR(st.st_mode) && st.st_uid == ::geteuid() && (st.st_mode & 07777) == 0700);
}

std::string ReadFile(const fs::path& path, bool publicCertificate = false) {
    Require(path.is_absolute() && path.native().find('\0') == std::string::npos && fs::canonical(path) == path);
    File file(::open(path.c_str(), O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK));
    struct stat st{};
    Require(::fstat(file.fd, &st) == 0 && S_ISREG(st.st_mode) && st.st_nlink == 1 &&
        st.st_size > 0 && st.st_size <= static_cast<off_t>(MaxBytes));
    if (publicCertificate)
        Require((st.st_uid == ::geteuid() || st.st_uid == 0) && (st.st_mode & 0022) == 0);
    else
        Require(st.st_uid == ::geteuid() && (st.st_mode & 07777) == 0600);
    std::string data(static_cast<std::size_t>(st.st_size), '\0');
    Require(::read(file.fd, data.data(), data.size()) == st.st_size);
    return data;
}

Json Parse(const std::string& bytes) {
    Require(bytes.find('\0') == std::string::npos);
    std::vector<std::set<std::string>> keys;
    using Event = Json::parse_event_t;
    auto data = Json::parse(bytes, [&](int depth, Event event, Json& value) {
        Require(depth <= 12);
        if (event == Event::object_start) keys.emplace_back();
        if (event == Event::object_end) keys.pop_back();
        if (event == Event::key) Require(keys.back().insert(value.get<std::string>()).second);
        return true;
    });
    Require(data.is_object());
    return data;
}

void Publish(const fs::path& path, const Json& data, const std::function<void()>& fence) {
    const auto bytes = data.dump();
    Require(bytes.size() <= MaxBytes);
    PrivateDirectory(path.parent_path());
    File directory(::open(path.parent_path().c_str(), O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC));
    auto temp = path.string() + ".XXXXXX";
    File file(::mkostemp(temp.data(), O_CLOEXEC));
    try {
        Require(::fchmod(file.fd, 0600) == 0 &&
            ::write(file.fd, bytes.data(), bytes.size()) == static_cast<ssize_t>(bytes.size()) &&
            ::fsync(file.fd) == 0);
        fence();
        Require(::rename(temp.c_str(), path.c_str()) == 0);
    } catch (...) {
        ::unlink(temp.c_str());
        throw;
    }
    Require(::fsync(directory.fd) == 0);
}

struct CurlRuntime {
    CurlRuntime() { Require(curl_global_init(CURL_GLOBAL_DEFAULT) == CURLE_OK); }
    ~CurlRuntime() { curl_global_cleanup(); }
};

std::size_t Receive(char* data, std::size_t size, std::size_t count, void* context) noexcept {
    auto& body = *static_cast<std::string*>(context);
    if (!size || count > (MaxBytes - body.size()) / size) return 0;
    try {
        body.append(data, size * count);
        return size * count;
    } catch (...) {
        return 0;
    }
}

Json Pull(const Json& config, const std::string& primary) {
    const auto url = config.at("origins").at(primary).get<std::string>() + "/v1/server-registry/snapshot";
    auto ca = ReadFile(config.at("ca").get<std::string>(), true);
    auto cert = ReadFile(config.at("certificate").get<std::string>(), true);
    auto key = ReadFile(config.at("key").get<std::string>());
    curl_blob trust{ca.data(), ca.size(), CURL_BLOB_NOCOPY};
    curl_blob client{cert.data(), cert.size(), CURL_BLOB_NOCOPY};
    curl_blob secret{key.data(), key.size(), CURL_BLOB_NOCOPY};
    std::string body;
    std::unique_ptr<CURL, decltype(&curl_easy_cleanup)> curl(curl_easy_init(), curl_easy_cleanup);
    Require(curl && (curl_version_info(CURLVERSION_NOW)->features & CURL_VERSION_ASYNCHDNS));
    const auto set = [&](CURLoption option, auto value) {
        Require(curl_easy_setopt(curl.get(), option, value) == CURLE_OK);
    };
    set(CURLOPT_URL, url.c_str());
#if LIBCURL_VERSION_NUM >= 0x075500
    set(CURLOPT_PROTOCOLS_STR, "https");
#else
    set(CURLOPT_PROTOCOLS, static_cast<long>(CURLPROTO_HTTPS));
#endif
    set(CURLOPT_PROXY, "");
    set(CURLOPT_FOLLOWLOCATION, 0L);
    set(CURLOPT_NOSIGNAL, 1L);
    set(CURLOPT_CONNECTTIMEOUT_MS, 1200L);
    set(CURLOPT_TIMEOUT_MS, 3000L);
    set(CURLOPT_SSLVERSION, static_cast<long>(CURL_SSLVERSION_TLSv1_3));
    set(CURLOPT_SSL_VERIFYPEER, 1L);
    set(CURLOPT_SSL_VERIFYHOST, 2L);
    set(CURLOPT_CAPATH, static_cast<const char*>(nullptr));
    set(CURLOPT_CAINFO_BLOB, &trust);
    set(CURLOPT_SSLCERT_BLOB, &client);
    set(CURLOPT_SSLKEY_BLOB, &secret);
    set(CURLOPT_WRITEFUNCTION, Receive);
    set(CURLOPT_WRITEDATA, &body);
    set(CURLOPT_MAXFILESIZE_LARGE, static_cast<curl_off_t>(MaxBytes));
    long status = 0;
    Require(curl_easy_perform(curl.get()) == CURLE_OK &&
        curl_easy_getinfo(curl.get(), CURLINFO_RESPONSE_CODE, &status) == CURLE_OK && status == 200);
    return Parse(body);
}

struct Lease {
    std::string primary;
    Seconds term;
    Seconds expires;
};

} // namespace

struct MeshRegistrySync::Worker {
    CurlRuntime runtime;
    Json config;
    std::string node;
    fs::path directory, leaseFile;
    HeartbeatSource heartbeat;
    std::unique_ptr<File> stateLock, heartbeatLock;
    std::atomic<Status> status{Status::Starting};
    std::atomic<Seconds> validUntil{0};
    std::atomic<bool> stopping{false};
    std::mutex mutex;
    std::condition_variable wake;
    std::thread thread;

    static std::unique_ptr<File> Lock(const fs::path& path) {
        auto file = std::make_unique<File>(::open(path.c_str(), O_CREAT | O_NOFOLLOW | O_CLOEXEC | O_RDWR, 0600));
        struct stat st{};
        Require(::fstat(file->fd, &st) == 0 && S_ISREG(st.st_mode) && st.st_uid == ::geteuid() &&
            st.st_nlink == 1 && ::flock(file->fd, LOCK_EX | LOCK_NB) == 0);
        return file;
    }

    Worker(const std::string& path, const std::string& source, HeartbeatSource input)
        : config(Parse(ReadFile(path))), node(config.at("node").get<std::string>()),
          directory(config.at("state_dir").get<std::string>()), leaseFile(config.at("lease_file").get<std::string>()) {
        if (const auto* registryPath = std::getenv("CELESTIA_SERVER_REGISTRY_CONFIG")) {
            const auto registry = Parse(ReadFile(registryPath));
            for (const auto* key : {"node", "environment", "deployment", "state_dir", "lease_file"})
                Require(config.at(key) == registry.at(key));
            Require(leaseFile != registryPath);
        }
        Require(Label(node) && Label(config.at("environment").get<std::string>()) &&
            Label(config.at("deployment").get<std::string>()));
        Require(leaseFile != path && leaseFile.is_absolute() && leaseFile.has_filename() &&
            leaseFile.native().find('\0') == std::string::npos && directory.native().find('\0') == std::string::npos);
        PrivateDirectory(directory);
        PrivateDirectory(leaseFile.parent_path());
        for (const auto* reserved : {"snapshot.json", "replica.json", "accepted.json", "handoff.json", "admission.json",
                                     "mesh-sync.lock", "daemon.lock"})
            Require(leaseFile != directory / reserved);
        for (const auto* field : {"ca", "certificate", "key"}) {
            const fs::path pem = config.at(field).get<std::string>();
            Require(pem.is_absolute() && pem != leaseFile);
        }
        const auto& origins = config.at("origins");
        Require(origins.is_object());
        for (auto it = origins.begin(); it != origins.end(); ++it)
            Require(Label(it.key()) && Origin(it.value().get<std::string>()));
        stateLock = Lock(directory / "mesh-sync.lock");
        if (source == "heartbeat") {
            Require(input.node == node && Origin(input.origin) && input.read);
            heartbeatLock = Lock(leaseFile.string() + ".lock");
            if (fs::exists(fs::symlink_status(leaseFile))) {
                const auto old = Parse(ReadFile(leaseFile));
                Require(old.size() == 3 && Label(old.at("primary").get<std::string>()) &&
                    Positive(old.at("term")) && Positive(old.at("expires_at")));
            }
            heartbeat = std::move(input);
        } else {
            Require(source == "postgres");
        }
        thread = std::thread([this] { Run(); });
    }

    ~Worker() {
        {
            std::lock_guard<std::mutex> guard(mutex);
            stopping = true;
        }
        wake.notify_all();
        thread.join();
        if (heartbeat.read) ::unlink(leaseFile.c_str());
    }

    // Only the heartbeat provider owns this file. PostgreSQL mode always
    // consumes the external publisher's lease and never substitutes another.
    Lease CurrentLease() const {
        if (heartbeat.read) {
            const auto election = heartbeat.read();
            const auto now = MeshRegistryClock::now();
            if (!election || !Label(election->primary) || election->candidate != election->primary ||
                !election->term || election->expiresAt <= now || election->expiresAt > now + std::chrono::seconds(90)) {
                ::unlink(leaseFile.c_str());
                throw std::runtime_error("No current mesh election");
            }
            const auto until = std::chrono::duration_cast<std::chrono::seconds>(election->expiresAt.time_since_epoch()).count();
            const Json lease{{"primary", election->primary}, {"term", election->term}, {"expires_at", until}};
            const auto previous = fs::exists(leaseFile) ? Parse(ReadFile(leaseFile)) : Json{};
            if (!previous.is_null()) {
                const auto term = Positive(previous.at("term"));
                Require(election->term > term || (election->term == term && previous.at("primary") == election->primary));
            }
            if (previous != lease) Publish(leaseFile, lease, [&] { Require(!stopping && MeshRegistryClock::now() < election->expiresAt); });
        }
        const auto data = Parse(ReadFile(leaseFile));
        Lease lease{data.at("primary").get<std::string>(), Positive(data.at("term")), Positive(data.at("expires_at"))};
        const auto now = Now();
        Require(Label(lease.primary) && lease.expires > now && lease.expires <= now + (heartbeat.read ? 90 : MaxAge));
        return lease;
    }

    void CheckProgress(const Json& snapshot) const {
        const auto term = Positive(snapshot.at("term"));
        const auto revision = Positive(snapshot.at("revision"));
        for (const auto* name : {"replica.json", "accepted.json", "snapshot.json"}) {
            const auto path = directory / name;
            if (!fs::exists(fs::symlink_status(path))) continue;
            const auto previous = Parse(ReadFile(path));
            const auto oldTerm = Positive(previous.at("term"));
            Require(term >= oldTerm);
            if (term != oldTerm) continue;
            const auto oldRevision = Positive(previous.at("revision"));
            Require(snapshot.at("primary") == previous.at("primary") && revision >= oldRevision);
            if (revision == oldRevision && previous.contains("instances"))
                Require(previous.at("instances") == snapshot.at("instances"));
        }
    }

    Status Tick() {
        PrivateDirectory(directory);
        PrivateDirectory(leaseFile.parent_path());
        const auto lease = CurrentLease();
        if (lease.primary == node) {
            validUntil = lease.expires;
            return Status::Primary;
        }
        auto snapshot = Pull(config, lease.primary);
        const auto now = Now();
        const auto until = Positive(snapshot.at("valid_until"));
        Require(snapshot.size() == 8 && Positive(snapshot.at("schema_version")) == 1 &&
            snapshot.at("environment") == config.at("environment") && snapshot.at("deployment") == config.at("deployment") &&
            snapshot.at("primary") == lease.primary && Positive(snapshot.at("term")) == lease.term &&
            snapshot.at("instances").is_array() && snapshot.at("instances").size() <= 128 &&
            now < until && until <= now + MaxAge);
        const auto revision = Positive(snapshot.at("revision"));
        std::set<std::pair<std::string, std::string>> identities;
        for (const auto& row : snapshot.at("instances")) {
            const auto service = row.at("service").get<std::string>();
            const auto id = row.at("id").get<std::string>();
            Require(Label(service) && Label(id) && identities.emplace(service, id).second &&
                Positive(row.at("instance_revision")) <= revision);
        }
        CheckProgress(snapshot);
        const auto expiry = std::min(until, lease.expires);
        snapshot["valid_until"] = expiry;
        Publish(directory / "replica.json", snapshot, [&] {
            const auto latest = CurrentLease();
            Require(!stopping && latest.primary == lease.primary && latest.term == lease.term &&
                latest.expires >= expiry && Now() < expiry);
        });
        validUntil = expiry;
        return Status::Replica;
    }

    void Run() {
        while (!stopping) {
            try { status = Tick(); }
            catch (...) { status = Status::Unavailable; }
            std::unique_lock<std::mutex> lock(mutex);
            wake.wait_for(lock, std::chrono::seconds(2), [this] { return stopping.load(); });
        }
    }
};

MeshRegistrySync::MeshRegistrySync(const std::string& config, const std::string& source, HeartbeatSource heartbeat)
    : worker_(std::make_unique<Worker>(config, source, std::move(heartbeat))) {}

MeshRegistrySync::Status MeshRegistrySync::GetStatus() const {
    const auto status = worker_->status.load();
    if (status != Status::Starting && worker_->validUntil.load() <= Now()) return Status::Unavailable;
    return status;
}

#else
namespace MeshCore {
struct MeshRegistrySync::Worker {};
MeshRegistrySync::MeshRegistrySync(const std::string&, const std::string&, HeartbeatSource) {
    throw std::runtime_error("MeshCore registry sync requires Linux");
}
MeshRegistrySync::Status MeshRegistrySync::GetStatus() const { return Status::Unavailable; }
#endif

MeshRegistrySync::~MeshRegistrySync() = default;

} // namespace MeshCore
