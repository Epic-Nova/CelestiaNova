#include "InfrastructureDashboard.h"

#include <openssl/crypto.h>
#include <openssl/evp.h>
#include <openssl/pem.h>

#include <algorithm>
#include <cstdlib>
#include <filesystem>
#include <memory>
#include <regex>
#include <string_view>

#ifdef _WIN32
#include <windows.h>
#include <sddl.h>
#else
#include <cerrno>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

namespace AegisDashboard::Infrastructure {
namespace {

void Check(bool valid) {
    if (!valid) throw std::runtime_error("Download rejected.");
}

struct Wipe {
    std::string& value;
    ~Wipe() { OPENSSL_cleanse(value.data(), value.size()); }
};

constexpr char Alphabet[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

bool CertificateChain(std::string_view contents) {
    constexpr std::string_view prefix = "-----BEGIN CERTIFICATE-----";
    constexpr std::string_view suffix = "-----END CERTIFICATE-----";
    unsigned count = 0;
    while (!contents.empty()) {
        const auto end = contents.find(suffix);
        if (contents.substr(0, prefix.size()) != prefix || end == contents.npos || ++count > 16) return false;
        const auto block = contents.substr(0, end + suffix.size());
        const auto payload = contents.substr(prefix.size(), end - prefix.size());
        if (payload.find_first_not_of("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=\r\n") !=
            payload.npos) return false;
        std::unique_ptr<BIO, decltype(&BIO_free)> bio(BIO_new_mem_buf(block.data(), static_cast<int>(block.size())), BIO_free);
        std::unique_ptr<X509, decltype(&X509_free)> cert(
            bio ? PEM_read_bio_X509(bio.get(), nullptr, nullptr, nullptr) : nullptr, X509_free);
        if (!cert) return false;
        contents.remove_prefix(block.size());
        while (!contents.empty() && (contents[0] == '\r' || contents[0] == '\n')) contents.remove_prefix(1);
    }
    return count != 0;
}

// Match KeyForge's single-device format, which excludes all wg-quick hooks.
bool Profile(std::string_view contents) {
    if (contents.size() > 16384) return false;
    unsigned section = 0;
    std::set<std::string_view> names;
    while (!contents.empty()) {
        auto line = contents.substr(0, contents.find('\n'));
        contents.remove_prefix(line.size() + (line.size() < contents.size()));
        if (!line.empty() && line.back() == '\r') line.remove_suffix(1);
        if (line.empty()) continue;
        if (line == "[Interface]" && !section) { ++section; continue; }
        if (line == "[Peer]" && section == 1) { ++section; continue; }
        const auto split = line.find(" = ");
        if (split == line.npos) return false;
        const auto key = line.substr(0, split);
        const auto value = line.substr(split + 3);
        if (!((section == 1 && (key == "PrivateKey" || key == "Address" || key == "DNS" || key == "MTU")) ||
              (section == 2 && (key == "PublicKey" || key == "Endpoint" || key == "AllowedIPs" ||
                                key == "PresharedKey" || key == "PersistentKeepalive")))) return false;
        if (!names.insert(key).second || value.empty() ||
            value.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-+:,/=[] ") !=
                value.npos) return false;
        if (key == "AllowedIPs" && value.find("/0") != value.npos) return false;
        if (key.find("Key") != key.npos && (value.size() != 44 || value[43] != '=' ||
                                            value.substr(0, 43).find_first_not_of(Alphabet) != value.npos)) return false;
    }
    return names.count("PrivateKey") && names.count("Address") && names.count("AllowedIPs") &&
           names.count("Endpoint") && names.count("PublicKey");
}

#ifdef _WIN32
void WriteNew(const std::string& name, std::string_view contents) {
    const auto* home = _wgetenv(L"USERPROFILE");
    Check(home && std::filesystem::path(home).is_absolute());
    const auto folder = std::filesystem::path(home) / L"CelestiaDownloads";
    PSECURITY_DESCRIPTOR security = nullptr;
    Check(ConvertStringSecurityDescriptorToSecurityDescriptorW(
        L"D:P(A;;FA;;;OW)", SDDL_REVISION_1, &security, nullptr));
    std::unique_ptr<void, decltype(&LocalFree)> descriptor(security, LocalFree);
    SECURITY_ATTRIBUTES attributes{sizeof(SECURITY_ATTRIBUTES), security, FALSE};
    Check(CreateDirectoryW(folder.c_str(), &attributes) || GetLastError() == ERROR_ALREADY_EXISTS);
    const auto flags = GetFileAttributesW(folder.c_str());
    Check(flags != INVALID_FILE_ATTRIBUTES && (flags & FILE_ATTRIBUTE_DIRECTORY) &&
          !(flags & FILE_ATTRIBUTE_REPARSE_POINT));
    const auto path = folder / name;
    HANDLE file = CreateFileW(path.c_str(), GENERIC_WRITE, 0, &attributes, CREATE_NEW,
                              FILE_ATTRIBUTE_NORMAL | FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
    Check(file != INVALID_HANDLE_VALUE);
    DWORD written = 0;
    const bool saved = WriteFile(file, contents.data(), static_cast<DWORD>(contents.size()), &written, nullptr)
        && written == contents.size() && FlushFileBuffers(file);
    const auto closed = CloseHandle(file);
    if (!saved || !closed) {
        DeleteFileW(path.c_str());
        Check(false);
    }
}
#else
struct Handle {
    int fd;
    ~Handle() { if (fd >= 0) ::close(fd); }
};

void WriteNew(const std::string& name, std::string_view contents) {
    const auto* home = std::getenv("HOME");
    Check(home && std::filesystem::path(home).is_absolute());
    const auto parent = std::filesystem::canonical(home);
    const auto folder = parent / "CelestiaDownloads";
    Check(::mkdir(folder.c_str(), 0700) == 0 || errno == EEXIST);
    const Handle directory{::open(folder.c_str(), O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC)};
    struct stat status{};
    Check(directory.fd >= 0 && ::fstat(directory.fd, &status) == 0 &&
          status.st_uid == ::geteuid() && (status.st_mode & 0777) == 0700);
    // Pin the checked directory even if its name changes during the write.
    Handle file{::openat(directory.fd, name.c_str(), O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC | O_NOFOLLOW, 0600)};
    Check(file.fd >= 0);
    try {
        while (!contents.empty()) {
            const auto amount = ::write(file.fd, contents.data(), contents.size());
            if (amount < 0 && errno == EINTR) continue;
            Check(amount > 0);
            contents.remove_prefix(static_cast<std::size_t>(amount));
        }
        Check(::fsync(file.fd) == 0);
        const auto closed = ::close(file.fd);
        file.fd = -1;
        Check(closed == 0);
    } catch (...) {
        ::unlinkat(directory.fd, name.c_str(), 0);
        throw;
    }
}
#endif

} // namespace

std::string SaveArtifact(Json& response) {
    auto& encoded = response.at("data").get_ref<std::string&>();
    Wipe input{encoded};
    const auto name = response.at("filename").get<std::string>();
    static const std::regex safeName(R"([a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}\.(conf|pem))");
    static const std::regex device(R"((CON|NUL|AUX|PRN|COM[0-9]|LPT[0-9])\..*)", std::regex::icase);
    Check(std::regex_match(name, safeName) && !std::regex_match(name, device));
    Check(!encoded.empty() && encoded.size() % 4 == 0 && encoded.size() <= 65536);
    const auto pad = encoded.back() != '=' ? 0u : (encoded[encoded.size() - 2] == '=' ? 2u : 1u);
    Check(std::string_view(encoded).substr(0, encoded.size() - pad).find_first_not_of(Alphabet) == std::string::npos);
    std::string decoded((encoded.size() / 4) * 3, '\0');
    Wipe output{decoded};
    const auto length = EVP_DecodeBlock(reinterpret_cast<unsigned char*>(decoded.data()),
        reinterpret_cast<const unsigned char*>(encoded.data()), static_cast<int>(encoded.size()));
    Check(length == static_cast<int>(decoded.size()));
    const auto content = std::string_view(decoded).substr(0, decoded.size() - pad);
    Check(name.substr(name.size() - 4) == ".pem" ? CertificateChain(content) : Profile(content));
    WriteNew(name, content);
    return name;
}

} // namespace AegisDashboard::Infrastructure
namespace AegisDashboard::Infrastructure {
namespace {
constexpr std::size_t ChunkBytes = 10752;
constexpr std::size_t FileLimit = 16 * 1024 * 1024;
}

Archive Archive::Read(const std::string& path) {
    const auto file = std::filesystem::u8path(path);
    Check(file.is_absolute() && file == file.lexically_normal() && path.find('\0') == std::string::npos);
    Check(file.extension() == ".zip" || file.extension() == ".html");
#ifdef _WIN32
    Check(path.find(':', 2) == std::string::npos && path.rfind("\\\\", 0) != 0 && path.rfind("//", 0) != 0);
#endif
    Check(std::filesystem::canonical(file) == file);
    Archive archive;
    archive.format = file.extension() == ".zip" ? "zip" : "html";
#ifdef _WIN32
    HANDLE fd = CreateFileW(file.c_str(), GENERIC_READ, FILE_SHARE_READ, nullptr, OPEN_EXISTING,
                            FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
    Check(fd != INVALID_HANDLE_VALUE);
    std::unique_ptr<void, decltype(&CloseHandle)> handle(fd, CloseHandle);
    BY_HANDLE_FILE_INFORMATION info{};
    Check(GetFileType(fd) == FILE_TYPE_DISK && GetFileInformationByHandle(fd, &info) &&
          !(info.dwFileAttributes & (FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT)) &&
          !info.nFileSizeHigh && info.nFileSizeLow > 0 && info.nFileSizeLow <= FileLimit);
    archive.data.resize(info.nFileSizeLow);
    DWORD received = 0;
    Check(ReadFile(fd, archive.data.data(), info.nFileSizeLow, &received, nullptr) && received == info.nFileSizeLow);
#else
    const Handle fd{::open(file.c_str(), O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC)};
    struct stat status{};
    Check(fd.fd >= 0 && ::fstat(fd.fd, &status) == 0 && S_ISREG(status.st_mode) && status.st_size > 0 &&
          static_cast<std::uintmax_t>(status.st_size) <= FileLimit);
    archive.data.resize(static_cast<std::size_t>(status.st_size));
    for (std::size_t offset = 0; offset < archive.data.size();) {
        const auto n = ::read(fd.fd, archive.data.data() + offset, archive.data.size() - offset);
        if (n < 0 && errno == EINTR) continue;
        Check(n > 0);
        offset += static_cast<std::size_t>(n);
    }
    char extra;
    Check(::read(fd.fd, &extra, 1) == 0);
#endif
    unsigned char hash[32];
    unsigned int length = 0;
    Check(EVP_Digest(archive.data.data(), archive.data.size(), hash, &length, EVP_sha256(), nullptr) == 1 &&
          length == 32);
    constexpr char hex[] = "0123456789abcdef";
    for (const auto byte : hash) {
        archive.digest.push_back(hex[byte >> 4]);
        archive.digest.push_back(hex[byte & 15]);
    }
    return archive;
}

Json Archive::Chunk(const std::string& id) const {
    Check(id.rfind("site:", 0) == 0 && offset < data.size());
    const auto bytes = (std::min)(data.size() - offset, ChunkBytes);
    std::string encoded(4 * ((bytes + 2) / 3) + 1, '\0');
    const int size = EVP_EncodeBlock(reinterpret_cast<unsigned char*>(encoded.data()),
        reinterpret_cast<const unsigned char*>(data.data() + offset), static_cast<int>(bytes));
    Check(size == static_cast<int>(encoded.size() - 1));
    encoded.pop_back();
    return {{"action", "dashboard"}, {"op", "upload"}, {"id", id}, {"offset", offset},
            {"total", data.size()}, {"format", format}, {"data", std::move(encoded)}};
}

void Archive::Advance(const Json& response) {
    const auto next = (std::min)(data.size(), offset + ChunkBytes);
    Check(next > offset && response.at("offset").is_number_unsigned() && response.at("offset") == next);
    if (next == data.size()) Check(response.at("artifact") == digest);
    offset = next;
}
} // namespace AegisDashboard::Infrastructure
