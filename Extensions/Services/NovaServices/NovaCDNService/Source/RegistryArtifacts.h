#pragma once

#include <cstdint>
#include <filesystem>
#include <string>
#include <string_view>

namespace NovaCDN {

inline constexpr std::uint64_t MaximumPublishedAssetBytes = 128ULL * 1024 * 1024;

bool IsSha256(std::string_view value);
std::string Digest(std::string_view bytes);
std::string ReadPublishedIndex(const std::filesystem::path& root, std::string_view expectedSha256);
std::string ReadPublishedAsset(const std::filesystem::path& root, const std::string& sha256, std::uint64_t size);
std::string ReadRegistryAsset(const std::filesystem::path& root, const std::string& sha256, std::uint64_t size);
std::string ReadAuthorityToken(const std::filesystem::path& path);

struct RegistryArtifact {
    std::string packageId;
    std::string version;
    std::string image;
    std::string imageId;
    std::string platform;
    std::uint64_t bytes;
    std::string sha256;
    bool digestPinned;
    std::string filename;
};

bool IsRegistryDirectoryAvailable(const std::filesystem::path& root);
RegistryArtifact VerifyRegistryArtifact(const std::filesystem::path& root, std::string_view packageKey,
                                       std::string_view version, std::string_view expectedSha256 = {});

} // namespace NovaCDN
