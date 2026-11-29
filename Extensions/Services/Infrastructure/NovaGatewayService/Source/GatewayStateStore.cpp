#include "GatewayProtocol.h"

#include <openssl/evp.h>
#include <openssl/rand.h>

#include <array>
#include <fstream>
#include <system_error>

#ifdef _WIN32
#include <windows.h>
#else
#include <cerrno>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

namespace Gateway {
namespace {

constexpr std::size_t MaxRecordBytes = 4096;

std::string Hex(const unsigned char* bytes, std::size_t size) {
    constexpr char digits[] = "0123456789abcdef";
    std::string text;
    text.reserve(size * 2);
    for (std::size_t i = 0; i < size; ++i) {
        text.push_back(digits[bytes[i] >> 4]);
        text.push_back(digits[bytes[i] & 15]);
    }
    return text;
}

std::string RandomSuffix() {
    std::array<unsigned char, 16> bytes{};
    if (RAND_bytes(bytes.data(), static_cast<int>(bytes.size())) != 1) {
        throw std::runtime_error("Gateway state entropy is unavailable.");
    }
    return Hex(bytes.data(), bytes.size());
}

void WriteNewFile(const std::filesystem::path& path, std::string_view contents) {
#ifdef _WIN32
    const HANDLE file = CreateFileW(path.c_str(), GENERIC_WRITE, 0, nullptr, CREATE_NEW,
                                   FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file == INVALID_HANDLE_VALUE) throw std::runtime_error("Gateway state file is unavailable.");
    DWORD bytes = 0;
    const DWORD size = static_cast<DWORD>(contents.size());
    const bool written = (contents.empty() || WriteFile(file, contents.data(), size, &bytes, nullptr)) &&
                         bytes == size && FlushFileBuffers(file);
    const bool closed = CloseHandle(file);
#else
    const int file = ::open(path.c_str(), O_CREAT | O_EXCL | O_WRONLY | O_CLOEXEC, 0600);
    if (file < 0) throw std::runtime_error("Gateway state file is unavailable.");
    std::size_t offset = 0;
    while (offset < contents.size()) {
        const auto result = ::write(file, contents.data() + offset, contents.size() - offset);
        if (result < 0 && errno == EINTR) continue;
        if (result <= 0) break;
        offset += static_cast<std::size_t>(result);
    }
    const bool written = offset == contents.size() && ::fsync(file) == 0;
    const bool closed = ::close(file) == 0;
#endif
    if (!written || !closed) {
        std::error_code ignored;
        std::filesystem::remove(path, ignored);
        throw std::runtime_error("Gateway state file could not be persisted.");
    }
}

void AtomicWrite(const std::filesystem::path& path, const Json& record) {
    auto temporary = path;
    temporary += "." + RandomSuffix() + ".tmp";
    WriteNewFile(temporary, record.dump() + '\n');
    try {
        std::filesystem::rename(temporary, path);
    } catch (...) {
        std::error_code ignored;
        std::filesystem::remove(temporary, ignored);
        throw;
    }
}

} // namespace

StateStore::StateStore(std::filesystem::path directory) : directory_(std::move(directory)) {
    if (directory_.empty()) throw std::runtime_error("Gateway state directory is required.");
    if (std::filesystem::create_directories(directory_)) {
        std::filesystem::permissions(directory_, std::filesystem::perms::owner_all);
    }
    const auto probe = directory_ / (".gateway-probe-" + RandomSuffix());
    WriteNewFile(probe, {});
    std::filesystem::remove(probe);
}

std::filesystem::path StateStore::PathFor(std::string_view shard) const {
    std::array<unsigned char, 32> digest{};
    unsigned int digestSize = 0;
    if (EVP_Digest(shard.data(), shard.size(), digest.data(), &digestSize, EVP_sha256(), nullptr) != 1 ||
        digestSize != digest.size()) {
        throw std::runtime_error("Gateway cannot identify a Shard record.");
    }
    return directory_ / (Hex(digest.data(), digest.size()) + ".json");
}

Json StateStore::Read(const std::filesystem::path& path) const {
    const auto entry = std::filesystem::symlink_status(path);
    if (!std::filesystem::exists(entry)) {
        return {{"revision", 0}, {"configuration", nullptr}};
    }
    if (!std::filesystem::is_regular_file(entry)) throw std::runtime_error("Invalid Gateway state record.");

    std::ifstream file(path, std::ios::binary);
    if (!file) throw std::runtime_error("Gateway state record is unavailable.");
    std::array<char, MaxRecordBytes + 1> bytes{};
    file.read(bytes.data(), static_cast<std::streamsize>(bytes.size()));
    if (!file.eof() || file.bad() || file.gcount() > static_cast<std::streamsize>(MaxRecordBytes)) {
        throw std::runtime_error("Invalid Gateway state record length.");
    }

    auto record = Json::parse(bytes.data(), bytes.data() + file.gcount(), nullptr, false);
    if (!Conforms(record, StateSchema())) throw std::runtime_error("Invalid Gateway state record.");
    return record;
}

Json StateStore::Get(std::string_view shard) {
    const auto path = PathFor(shard);
    const std::lock_guard<std::mutex> lock(mutex_);
    return Read(path);
}

Json StateStore::Set(std::string_view shard, std::int64_t expectedRevision, const Json& configuration) {
    const auto path = PathFor(shard);
    const std::lock_guard<std::mutex> lock(mutex_);
    const auto record = Read(path);
    const auto revision = record.at("revision").get<std::int64_t>();
    if (expectedRevision != revision) {
        throw Fault(409, "revision_conflict", "The expected revision differs from the current revision.",
                    {{"current_revision", revision}});
    }
    const auto& current = record.at("configuration");
    if (!current.is_null() && current.at("cpu_millicores") == configuration.at("cpu_millicores") &&
        current.at("memory_bytes") == configuration.at("memory_bytes")) {
        return record;
    }
    if (revision == MaxSafeInteger) {
        throw Fault(409, "revision_exhausted", "The configuration revision limit has been reached.");
    }
    Json next = {{"revision", revision + 1}, {"configuration", configuration}};
    AtomicWrite(path, next);
    return next;
}

} // namespace Gateway
