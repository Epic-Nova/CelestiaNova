#include "RegistryArtifacts.h"

#include "json.hpp"
#include <openssl/evp.h>

#include <algorithm>
#include <array>
#include <memory>
#include <regex>
#include <set>
#include <stdexcept>
#include <vector>

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#else
#include <cerrno>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

namespace NovaCDN {
namespace {

using Json = nlohmann::json;
namespace fs = std::filesystem;

constexpr std::size_t ReadChunkBytes = 64 * 1024;
constexpr std::uint64_t MaximumManifestBytes = 16 * 1024;
constexpr std::uint64_t MaximumCdnIndexBytes = 1024 * 1024;
constexpr std::uint64_t MaximumArchiveBytes = 16ULL * 1024 * 1024 * 1024;

#ifdef _WIN32
struct Handle {
    HANDLE value;
    ~Handle() { if (value != INVALID_HANDLE_VALUE) CloseHandle(value); }
};
#else
struct Handle {
    int value;
    ~Handle() { if (value >= 0) close(value); }
};
#endif

class LocalNode {
public:
    explicit LocalNode(const fs::path& path)
#ifdef _WIN32
        : path_(path), handle_{Open(path_, true)}
#else
        : handle_{open(path.c_str(), DirectoryFlags)}
#endif
    {
        CheckKind(true);
    }

    LocalNode(const LocalNode& parent, const std::string& name, bool directory)
#ifdef _WIN32
        : path_(parent.path_ / name), handle_{Open(path_, directory)}
#else
        : handle_{openat(parent.handle_.value, name.c_str(), directory ? DirectoryFlags : FileFlags)}
#endif
    {
        CheckKind(directory);
    }

    LocalNode(const LocalNode&) = delete;
    LocalNode& operator=(const LocalNode&) = delete;

    std::uint64_t Bytes() const { return size_; }

    std::size_t Read(char* data, std::size_t capacity) const {
#ifdef _WIN32
        DWORD count = 0;
        if (ReadFile(handle_.value, data, static_cast<DWORD>(capacity), &count, nullptr)) return count;
#else
        ssize_t count;
        do {
            count = read(handle_.value, data, capacity);
        } while (count < 0 && errno == EINTR);
        if (count >= 0) return static_cast<std::size_t>(count);
#endif
        throw std::runtime_error("Registry entry could not be read.");
    }

private:
    void CheckKind(bool directory) {
#ifdef _WIN32
        BY_HANDLE_FILE_INFORMATION information{};
        if (handle_.value != INVALID_HANDLE_VALUE && GetFileType(handle_.value) == FILE_TYPE_DISK &&
            GetFileInformationByHandle(handle_.value, &information) &&
            (information.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) == 0 &&
            directory == ((information.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) != 0)) {
            size_ = (static_cast<std::uint64_t>(information.nFileSizeHigh) << 32) | information.nFileSizeLow;
            return;
        }
#else
        struct stat attributes{};
        if (handle_.value >= 0 && fstat(handle_.value, &attributes) == 0 &&
            (directory ? S_ISDIR(attributes.st_mode) : S_ISREG(attributes.st_mode)) &&
            attributes.st_size >= 0) {
            size_ = static_cast<std::uint64_t>(attributes.st_size);
            return;
        }
#endif
        throw std::runtime_error("Registry entry is unavailable or has an unexpected type.");
    }

#ifdef _WIN32
    static HANDLE Open(const fs::path& path, bool directory) {
        const auto access = directory ? FILE_READ_ATTRIBUTES : GENERIC_READ;
        const auto flags = FILE_FLAG_OPEN_REPARSE_POINT | (directory ? FILE_FLAG_BACKUP_SEMANTICS : 0);
        // Keep the ancestor directory handles open to prevent replacement during traversal.
        return CreateFileW(path.c_str(), access, FILE_SHARE_READ, nullptr, OPEN_EXISTING, flags, nullptr);
    }
    const fs::path path_;
#else
    static constexpr int FileFlags = O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK;
    static constexpr int DirectoryFlags = FileFlags | O_DIRECTORY;
#endif
    const Handle handle_;
    std::uint64_t size_ = 0;
};

fs::path CheckedRoot(const fs::path& root) {
    if (!root.is_absolute() || root.native().size() > 4096) {
        throw std::runtime_error("Configure an absolute local registry artifact directory.");
    }
#ifdef _WIN32
    const auto drive = root.root_name().native();
    if (drive.size() != 2 || drive[1] != L':' || GetDriveTypeW(root.root_path().c_str()) == DRIVE_REMOTE) {
        throw std::runtime_error("Configure a local registry artifact directory.");
    }
#endif
    auto normalized = root.lexically_normal();
    return normalized.has_filename() ? normalized : normalized.parent_path();
}

} // namespace

bool IsSha256(std::string_view value) {
    return value.size() == 64 && std::all_of(value.begin(), value.end(), [](char c) {
        return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f');
    });
}

namespace {

bool IsVersion(std::string_view value) {
    static const std::regex version(R"(^[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z]+(?:[.-][0-9A-Za-z]+)*)?$)");
    return value.size() <= 64 && std::regex_match(value.begin(), value.end(), version);
}

std::string ReadBounded(const LocalNode& file, std::uint64_t maximum) {
    if (file.Bytes() > maximum) {
        throw std::runtime_error("Artifact has an invalid size.");
    }
    std::string content(static_cast<std::size_t>(file.Bytes()), '\0');
    std::size_t offset = 0;
    while (offset < content.size()) {
        const auto count = file.Read(content.data() + offset, content.size() - offset);
        if (count == 0) throw std::runtime_error("Artifact changed during verification.");
        offset += count;
    }
    char extra;
    if (file.Read(&extra, 1) != 0) throw std::runtime_error("Artifact changed during verification.");
    return content;
}

Json ParseManifest(const std::string& text) {
    std::vector<std::set<std::string>> keys;
    const auto rememberKeys = [&](int depth, Json::parse_event_t event, Json& value) {
        if (depth > 2 || event == Json::parse_event_t::array_start) {
            throw std::runtime_error("Invalid development artifact manifest structure.");
        }
        if (event == Json::parse_event_t::object_start) keys.emplace_back();
        if (event == Json::parse_event_t::object_end) keys.pop_back();
        if (event == Json::parse_event_t::key && !keys.back().insert(value.get<std::string>()).second) {
            throw std::runtime_error("Duplicate field in development artifact manifest.");
        }
        return true;
    };
    return Json::parse(text, rememberKeys, false);
}

RegistryArtifact ParseArtifact(const std::string& text, std::string_view version, bool digestPinned) {
    static const std::regex platform(R"(^[a-z0-9]{1,16}/[a-z0-9]{1,16}$)");
    static const std::regex packageIdPattern(R"(^[a-z0-9][a-z0-9._-]{0,95}$)");
    static const std::regex imageRepository(R"(^[a-z0-9][a-z0-9._/-]{0,127}$)");
    static const std::regex archiveName(R"(^[a-zA-Z0-9][a-zA-Z0-9._-]{0,109}\.tar$)");
    try {
        const auto manifest = ParseManifest(text);
        if (!manifest.is_object() || manifest.size() != 9 ||
            !manifest.at("schemaVersion").is_number_unsigned() || manifest.at("schemaVersion") != 1 ||
            manifest.at("kind") != "docker-image-archive" || manifest.at("channel") != "development" ||
            !manifest.at("version").is_string() ||
            std::string_view(manifest.at("version").get_ref<const std::string&>()) != version) {
            throw std::runtime_error("Invalid development artifact manifest.");
        }
        const auto packageId = manifest.at("packageId").get<std::string>();
        const auto image = manifest.at("image").get<std::string>();
        const auto tag = ":" + std::string(version);
        const auto tagged = image.size() > tag.size() && image.compare(image.size() - tag.size(), tag.size(), tag) == 0;
        const auto repository = tagged ? std::string_view(image).substr(0, image.size() - tag.size()) : std::string_view{};
        const auto imageId = manifest.at("imageId").get<std::string>();
        const auto target = manifest.at("platform").get<std::string>();
        const auto& archive = manifest.at("archive");
        if (!std::regex_match(packageId, packageIdPattern) || !tagged ||
            repository.back() == '/' || repository.find("..") != std::string_view::npos || repository.find("//") != std::string_view::npos ||
            !std::regex_match(repository.begin(), repository.end(), imageRepository) ||
            imageId.size() != 71 || imageId.compare(0, 7, "sha256:") != 0 ||
            !IsSha256(std::string_view(imageId).substr(7)) || !std::regex_match(target, platform) ||
            !archive.is_object() || archive.size() != 3 ||
            !archive.at("size").is_number_unsigned()) {
            throw std::runtime_error("Invalid development artifact metadata.");
        }
        const auto bytes = archive.at("size").get<std::uint64_t>();
        const auto digest = archive.at("sha256").get<std::string>();
        const auto filename = archive.at("name").get<std::string>();
        if (bytes == 0 || bytes > MaximumArchiveBytes || !IsSha256(digest) ||
            filename.find("..") != std::string::npos || !std::regex_match(filename, archiveName)) {
            throw std::runtime_error("Invalid development archive size or SHA-256.");
        }
        return {packageId, std::string(version), image, imageId, target, bytes, digest, digestPinned, filename};
    } catch (const Json::exception&) {
        throw std::runtime_error("Invalid development artifact manifest.");
    }
}

std::string DigestHex(const unsigned char* bytes, unsigned int length) {
    constexpr auto hex = "0123456789abcdef";
    std::string digest;
    digest.reserve(length * 2);
    for (unsigned int offset = 0; offset < length; ++offset) {
        digest.push_back(hex[bytes[offset] >> 4]);
        digest.push_back(hex[bytes[offset] & 0x0F]);
    }
    return digest;
}

std::string Sha256(const LocalNode& archive, std::uint64_t expectedBytes) {
    std::unique_ptr<EVP_MD_CTX, decltype(&EVP_MD_CTX_free)> context(EVP_MD_CTX_new(), &EVP_MD_CTX_free);
    if (!context || EVP_DigestInit_ex(context.get(), EVP_sha256(), nullptr) != 1) {
        throw std::runtime_error("Registry SHA-256 could not be initialized.");
    }
    std::array<char, ReadChunkBytes> buffer{};
    for (std::uint64_t remaining = expectedBytes; remaining != 0;) {
        const auto capacity = static_cast<std::size_t>(std::min<std::uint64_t>(remaining, buffer.size()));
        const auto count = archive.Read(buffer.data(), capacity);
        if (count == 0) throw std::runtime_error("Registry archive size changed during verification.");
        if (EVP_DigestUpdate(context.get(), buffer.data(), count) != 1) {
            throw std::runtime_error("Registry archive could not be hashed.");
        }
        remaining -= count;
    }
    if (archive.Read(buffer.data(), 1) != 0) {
        throw std::runtime_error("Registry archive size changed during verification.");
    }
    std::array<unsigned char, EVP_MAX_MD_SIZE> bytes{};
    unsigned int length = 0;
    if (EVP_DigestFinal_ex(context.get(), bytes.data(), &length) != 1 || length != 32) {
        throw std::runtime_error("Registry SHA-256 could not be finalized.");
    }
    return DigestHex(bytes.data(), length);
}

} // namespace

std::string Digest(std::string_view bytes) {
    std::array<unsigned char, EVP_MAX_MD_SIZE> digest{};
    unsigned int length = 0;
    if (EVP_Digest(bytes.data(), bytes.size(), digest.data(), &length, EVP_sha256(), nullptr) != 1 || length != 32) {
        throw std::runtime_error("Artifact SHA-256 could not be computed.");
    }
    return DigestHex(digest.data(), length);
}

std::string ReadPublishedIndex(const std::filesystem::path& root, std::string_view expectedSha256) {
    if (!IsSha256(expectedSha256)) throw std::runtime_error("Configure a trusted SHA-256 for the CDN index.");
    const LocalNode publisher(CheckedRoot(root));
    const LocalNode index(publisher, "index.json", false);
    auto bytes = ReadBounded(index, MaximumCdnIndexBytes);
    if (bytes.empty() || Digest(bytes) != expectedSha256) throw std::runtime_error("CDN index does not match its pin.");
    return bytes;
}

std::string ReadPublishedAsset(const std::filesystem::path& root, const std::string& sha256, std::uint64_t size) {
    if (!IsSha256(sha256) || size > MaximumPublishedAssetBytes) {
        throw std::runtime_error("Invalid CDN asset declaration.");
    }
    const LocalNode publisher(CheckedRoot(root));
    const LocalNode objects(publisher, "objects", true);
    const LocalNode blob(objects, sha256, false);
    if (blob.Bytes() != size) throw std::runtime_error("CDN asset size does not match its declaration.");
    auto bytes = ReadBounded(blob, size);
    if (Digest(bytes) != sha256) throw std::runtime_error("CDN asset does not match its digest.");
    return bytes;
}

std::string ReadRegistryAsset(const std::filesystem::path& root, const std::string& sha256, std::uint64_t size) {
    if (!IsSha256(sha256) || size == 0 || size > MaximumPublishedAssetBytes) {
        throw std::runtime_error("Invalid registry asset declaration.");
    }
    const LocalNode publisher(CheckedRoot(root));
    const LocalNode blob(publisher, sha256, false);
    if (blob.Bytes() != size) throw std::runtime_error("Registry asset size does not match its declaration.");
    auto bytes = ReadBounded(blob, size);
    if (Digest(bytes) != sha256) throw std::runtime_error("Registry asset does not match its digest.");
    return bytes;
}

std::string ReadAuthorityToken(const std::filesystem::path& path) {
    if (path.filename().empty() || path.filename() == "." || path.filename() == "..") {
        throw std::runtime_error("Configure a protected CDN verifier credential file.");
    }
    const LocalNode parent(CheckedRoot(path.parent_path()));
    const LocalNode credential(parent, path.filename().u8string(), false);
    auto token = ReadBounded(credential, 45);
    if (!token.empty() && token.back() == '\n') token.pop_back();
    if (!token.empty() && token.back() == '\r') token.pop_back();
    if (token.size() != 43 || std::any_of(token.begin(), token.end(), [](char c) {
        return !(c >= '0' && c <= '9') && !(c >= 'A' && c <= 'Z') &&
            !(c >= 'a' && c <= 'z') && c != '_' && c != '-';
    })) throw std::runtime_error("Invalid CDN verifier credential.");
    return token;
}

bool IsRegistryDirectoryAvailable(const std::filesystem::path& root) {
    try {
        const LocalNode registry(CheckedRoot(root));
        const LocalNode packages(registry, "packages", true);
        return true;
    } catch (const std::runtime_error&) {
        return false;
    }
}

RegistryArtifact VerifyRegistryArtifact(const std::filesystem::path& root, std::string_view packageKey,
                                       std::string_view version, std::string_view expectedSha256) {
    static const std::regex packageKeyPattern(R"(^[a-z0-9][a-z0-9.-]{0,79}$)");
    if (!IsVersion(version) || packageKey.size() > 80 || packageKey.find("..") != std::string_view::npos ||
        !std::regex_match(packageKey.begin(), packageKey.end(), packageKeyPattern)) {
        throw std::runtime_error("Supply a registry package key and an exact version.");
    }
    if (!expectedSha256.empty() && !IsSha256(expectedSha256)) {
        throw std::runtime_error("Supply a lowercase hexadecimal SHA-256 digest.");
    }
    const LocalNode registry(CheckedRoot(root));
    const LocalNode packages(registry, "packages", true);
    const LocalNode package(packages, std::string(packageKey) + "-" + std::string(version), true);
    const LocalNode manifest(package, "manifest.json", false);
    const auto artifact = ParseArtifact(ReadBounded(manifest, MaximumManifestBytes), version, !expectedSha256.empty());
    if (!expectedSha256.empty() && artifact.sha256 != expectedSha256) {
        throw std::runtime_error("Registry manifest differs from the expected SHA-256 digest.");
    }
    const LocalNode sidecar(package, artifact.filename + ".sha256", false);
    if (ReadBounded(sidecar, 192) != artifact.sha256 + "  " + artifact.filename + '\n') {
        throw std::runtime_error("Registry checksum file differs from the manifest.");
    }
    const LocalNode archive(package, artifact.filename, false);
    if (archive.Bytes() != artifact.bytes || Sha256(archive, artifact.bytes) != artifact.sha256) {
        throw std::runtime_error("Registry archive differs from the manifest.");
    }
    return artifact;
}

} // namespace NovaCDN
