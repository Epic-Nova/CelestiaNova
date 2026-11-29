#include "WorkloadStore.h"

#include <openssl/crypto.h>

#include <chrono>
#include <fstream>
#include <stdexcept>

#ifdef _WIN32
#include <windows.h>
#else
#include <cerrno>
#include <fcntl.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

namespace KeyForge::Workload {
namespace {

constexpr std::size_t MaxRegistryBytes = 64 * 1024 * 1024;

std::int64_t NowMs() {
    return std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::system_clock::now().time_since_epoch()).count();
}

std::string Name(const WorkloadIdentity& identity) {
    return Json::array({identity.Shard, identity.Instance}).dump();
}

Json LoadState(const std::filesystem::path& path, const Json& initial) {
    if (!std::filesystem::exists(path)) return initial;
    const auto state = Json::parse(ReadBoundedFile(path, MaxRegistryBytes));
    if (!state.is_object() || state.value("version", 0) != 1) throw std::runtime_error("Invalid KeyForge state");
    for (const auto& item : initial.items()) {
        if (item.value().is_object() && (!state.contains(item.key()) || !state.at(item.key()).is_object())) {
            throw std::runtime_error("Invalid KeyForge state");
        }
    }
    return state;
}

void WriteProtected(const std::filesystem::path& destination, const std::string& contents) {
    auto temporary = destination;
    temporary += "." + RandomId();
#ifdef _WIN32
    HANDLE file = CreateFileW(temporary.c_str(), GENERIC_WRITE, 0, nullptr, CREATE_NEW, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file == INVALID_HANDLE_VALUE) throw std::runtime_error("Could not create KeyForge state");
    DWORD written = 0;
    const bool stored = WriteFile(file, contents.data(), static_cast<DWORD>(contents.size()), &written, nullptr)
        && written == contents.size() && FlushFileBuffers(file);
    CloseHandle(file);
    if (!stored || !MoveFileExW(temporary.c_str(), destination.c_str(), MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH)) {
        DeleteFileW(temporary.c_str());
        throw std::runtime_error("Could not commit KeyForge state");
    }
#else
    const int fd = ::open(temporary.c_str(), O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (fd < 0) throw std::runtime_error("Could not create KeyForge state");
    std::size_t offset = 0;
    while (offset < contents.size()) {
        const auto written = ::write(fd, contents.data() + offset, contents.size() - offset);
        if (written < 0 && errno == EINTR) continue;
        if (written <= 0) break;
        offset += static_cast<std::size_t>(written);
    }
    const bool flushed = offset == contents.size() && ::fsync(fd) == 0;
    const bool closed = ::close(fd) == 0;
    if (!flushed || !closed || ::rename(temporary.c_str(), destination.c_str()) != 0) {
        ::unlink(temporary.c_str());
        throw std::runtime_error("Could not commit KeyForge state");
    }
#endif
}

bool IsAlphaNumeric(char character, bool upper) {
    return (character >= 'a' && character <= 'z') || (character >= '0' && character <= '9')
        || (upper && character >= 'A' && character <= 'Z');
}

bool ValidId(std::string_view value, std::size_t limit, bool upper) {
    if (value.empty() || value.size() > limit || !IsAlphaNumeric(value.front(), upper)) return false;
    for (const auto character : value) {
        if (!IsAlphaNumeric(character, upper) && character != '.' && character != '-' && character != '_' && character != ':') return false;
    }
    return true;
}

Json LeaseResponse(const Json& record, const std::string& token) {
    return {{"key_id", record.at("key_id")}, {"lease_token", token}, {"expires_at", record.at("expires_at")}};
}

} // namespace

struct WorkloadStore::StateLock {
    explicit StateLock(const std::filesystem::path& path) {
#ifdef _WIN32
        File = CreateFileW(path.c_str(), GENERIC_READ | GENERIC_WRITE, 0, nullptr, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
        if (File == INVALID_HANDLE_VALUE) throw std::runtime_error("KeyForge state is already open or inaccessible");
#else
        File = ::open(path.c_str(), O_CREAT | O_RDWR | O_CLOEXEC | O_NOFOLLOW, 0600);
        if (File < 0 || ::flock(File, LOCK_EX | LOCK_NB) != 0) {
            if (File >= 0) ::close(File);
            throw std::runtime_error("KeyForge state is already open or inaccessible");
        }
#endif
    }

    ~StateLock() {
#ifdef _WIN32
        CloseHandle(File);
#else
        ::close(File);
#endif
    }

#ifdef _WIN32
    HANDLE File = INVALID_HANDLE_VALUE;
#else
    int File = -1;
#endif
};

std::string ReadBoundedFile(const std::filesystem::path& path, std::size_t maxBytes) {
    if (!std::filesystem::is_regular_file(path)) throw std::runtime_error("Invalid KeyForge input file");
    std::ifstream input(path, std::ios::binary);
    if (!input) throw std::runtime_error("Could not read KeyForge input");
    std::string contents;
    char buffer[8192];
    while (input.read(buffer, sizeof(buffer)) || input.gcount() > 0) {
        const auto count = static_cast<std::size_t>(input.gcount());
        if (contents.size() + count > maxBytes) throw std::runtime_error("KeyForge input exceeds size bound");
        contents.append(buffer, count);
    }
    if (!input.eof()) throw std::runtime_error("Could not read KeyForge input");
    return contents;
}

bool ValidShard(std::string_view value) { return ValidId(value, 255, true); }
bool ValidInstance(std::string_view value) { return ValidId(value, 128, false); }

WorkloadStore::WorkloadStore(std::filesystem::path path, std::string_view rootKey)
    : RegistryPath_(std::move(path)), KeyValuePath_(RegistryPath_.parent_path() / "kvs.json"),
      InstanceEncryptionKey_(Hmac(rootKey, "celestia:private-key-at-rest")),
      LeaseKey_(Hmac(rootKey, "celestia:lease-credential")),
      ValueEncryptionKey_(Hmac(rootKey, "celestia:kvs-at-rest")) {
    if (rootKey.size() != 32 || RegistryPath_.filename() == KeyValuePath_.filename()
        || RegistryPath_.filename() == ".keyforge-workload.lock"
        || !std::filesystem::is_directory(std::filesystem::absolute(RegistryPath_).parent_path())) {
        throw std::runtime_error("Invalid KeyForge state location or root credential");
    }
    Lock_ = std::make_unique<StateLock>(RegistryPath_.parent_path() / ".keyforge-workload.lock");
    Registry_ = LoadState(RegistryPath_, {{"version", 1}, {"enrollments", Json::object()}, {"instances", Json::object()}});
    KeyValues_ = LoadState(KeyValuePath_, {{"version", 1}, {"entries", Json::object()}});
}

WorkloadStore::~WorkloadStore() {
    for (auto* key : {&InstanceEncryptionKey_, &LeaseKey_, &ValueEncryptionKey_}) OPENSSL_cleanse(key->data(), key->size());
}

void WorkloadStore::CommitRegistry(Json next) {
    const auto contents = next.dump();
    if (contents.size() > MaxRegistryBytes) throw std::runtime_error("KeyForge registry is full");
    WriteProtected(RegistryPath_, contents);
    Registry_ = std::move(next);
}

const Json* WorkloadStore::Current(const WorkloadIdentity& identity) const {
    const auto& instances = Registry_.at("instances");
    const auto record = instances.find(Name(identity));
    if (record == instances.end() || record->value("terminated", false)
        || record->value("expires_at", std::int64_t{0}) <= NowMs()) return nullptr;
    return &*record;
}

const Json* WorkloadStore::Lease(const WorkloadIdentity& identity, std::string_view token) const {
    const auto* record = Current(identity);
    if (!record || record->value("ip", "") != identity.Peer || !Equal(record->value("lease_digest", ""), DigestHex(token))) return nullptr;
    return record;
}

Json WorkloadStore::Enroll(const WorkloadIdentity& identity) {
    std::scoped_lock lock(Mutex_);
    const auto name = Name(identity);
    const auto& enrollments = Registry_.at("enrollments");
    const auto existing = enrollments.find(name);
    if (Registry_.at("instances").contains(name)
        || (existing != enrollments.end() && existing->value("expires_at", std::int64_t{0}) > NowMs())) return {};
    const auto token = EncodeBase64Url(RandomBytes(32));
    const auto expiresAt = NowMs() + 600000;
    auto next = Registry_;
    next["enrollments"][name] = {{"ticket_digest", DigestHex(token)}, {"expires_at", expiresAt}};
    CommitRegistry(std::move(next));
    return {{"enrollment_token", token}, {"expires_at", expiresAt}};
}

Json WorkloadStore::Register(const WorkloadIdentity& identity, std::string_view ticket) {
    std::scoped_lock lock(Mutex_);
    const auto name = Name(identity);
    const auto token = EncodeBase64Url(Hmac(LeaseKey_, ticket));
    const auto digest = DigestHex(token);
    if (Registry_.at("instances").contains(name)) {
        const auto* record = Lease(identity, token);
        return record && record->value("retry_until", std::int64_t{0}) > NowMs() ? LeaseResponse(*record, token) : Json{};
    }
    const auto& enrollments = Registry_.at("enrollments");
    const auto requested = enrollments.find(name);
    if (requested == enrollments.end() || requested->value("expires_at", std::int64_t{0}) <= NowMs()
        || !Equal(requested->value("ticket_digest", ""), DigestHex(ticket))) return {};
    auto [privatePem, publicPem] = GenerateInstanceKeys();
    const auto kid = RandomId();
    Json sealed;
    try {
        sealed = Seal(InstanceEncryptionKey_, privatePem, kid);
    } catch (...) {
        OPENSSL_cleanse(privatePem.data(), privatePem.size());
        throw;
    }
    OPENSSL_cleanse(privatePem.data(), privatePem.size());
    const Json record = {{"key_id", kid}, {"public_key", std::move(publicPem)}, {"sealed", std::move(sealed)},
        {"expires_at", NowMs() + 90000}, {"retry_until", requested->at("expires_at")}, {"lease_digest", digest}, {"ip", identity.Peer}};
    auto next = Registry_;
    next["instances"][name] = record;
    next["enrollments"].erase(name);
    CommitRegistry(std::move(next));
    return LeaseResponse(record, token);
}

Json WorkloadStore::Authorize(const WorkloadIdentity& identity) {
    std::scoped_lock lock(Mutex_);
    const auto* record = Current(identity);
    if (!record || record->value("ip", "") != identity.Peer) return {};
    return {{"key_id", record->at("key_id")}, {"public_key", record->at("public_key")}};
}

bool WorkloadStore::Active(const WorkloadIdentity& identity, std::string_view kid) {
    std::scoped_lock lock(Mutex_);
    const auto* record = Current(identity);
    return record && !kid.empty() && record->value("key_id", "") == kid;
}

Json WorkloadStore::Heartbeat(const WorkloadIdentity& identity, std::string_view lease) {
    std::scoped_lock lock(Mutex_);
    if (!Lease(identity, lease)) return {};
    const auto expiresAt = NowMs() + 90000;
    auto next = Registry_;
    next["instances"][Name(identity)]["expires_at"] = expiresAt;
    CommitRegistry(std::move(next));
    return {{"expires_at", expiresAt}};
}

bool WorkloadStore::Terminate(const WorkloadIdentity& identity, std::string_view lease) {
    std::scoped_lock lock(Mutex_);
    const auto name = Name(identity);
    const auto& instances = Registry_.at("instances");
    const auto record = instances.find(name);
    if (record == instances.end() || record->value("ip", "") != identity.Peer
        || !Equal(record->value("lease_digest", ""), DigestHex(lease))) return false;
    if (record->value("terminated", false)) return true;
    auto next = Registry_;
    next["instances"][name] = {{"key_id", record->at("key_id")}, {"ip", identity.Peer},
        {"lease_digest", record->at("lease_digest")}, {"terminated", true}};
    CommitRegistry(std::move(next));
    return true;
}

std::string WorkloadStore::Decrypt(const WorkloadIdentity& identity, std::string_view lease, std::string_view ciphertext) {
    Json sealed;
    std::string kid;
    {
        std::scoped_lock lock(Mutex_);
        const auto* record = Lease(identity, lease);
        if (!record) return {};
        sealed = record->at("sealed");
        kid = record->at("key_id").get<std::string>();
    }
    try {
        auto result = UnwrapJwe(sealed, InstanceEncryptionKey_, kid, ciphertext);
        return Active(identity, kid) ? result : std::string{};
    } catch (...) {
        return {};
    }
}

Json WorkloadStore::AccessValue(const WorkloadIdentity& identity, std::string_view kid, const std::string& name, const Json* value, int& status) {
    std::scoped_lock lock(Mutex_);
    const auto* instance = Current(identity);
    if (!instance || instance->value("key_id", "") != kid || instance->value("ip", "") != identity.Peer) {
        status = 403;
        return {};
    }
    const auto id = Json::array({identity.Shard, name}).dump();
    const auto& entries = KeyValues_.at("entries");
    if (!value) {
        const auto record = entries.find(id);
        if (record == entries.end()) {
            status = 404;
            return {};
        }
        return {{"value", Json::parse(Open(ValueEncryptionKey_, *record, id))}};
    }
    auto plaintext = value->dump();
    if (plaintext.size() > 16384 || (!entries.contains(id) && entries.size() >= 2048)) {
        status = plaintext.size() > 16384 ? 413 : 507;
        OPENSSL_cleanse(plaintext.data(), plaintext.size());
        return {};
    }
    auto next = KeyValues_;
    next["entries"][id] = Seal(ValueEncryptionKey_, plaintext, id);
    OPENSSL_cleanse(plaintext.data(), plaintext.size());
    WriteProtected(KeyValuePath_, next.dump());
    KeyValues_ = std::move(next);
    return {{"stored", true}};
}

} // namespace KeyForge::Workload
