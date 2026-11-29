#include "ArtifactRegistry.h"

#include <algorithm>
#include <array>
#include <cstdlib>
#include <fstream>
#include <random>
#include <regex>
#include <stdexcept>

namespace ContentForgePackages {
namespace {
namespace fs = std::filesystem;

class PendingArtifact {
public:
    explicit PendingArtifact(const fs::path& cache) {
        std::random_device entropy;
        for (int attempt = 0; attempt < 16; ++attempt) {
            const auto candidate = cache / (".pending-" + std::to_string(entropy()) + "-" + std::to_string(entropy()));
            if (fs::create_directory(candidate)) {
                directory_ = candidate;
                return;
            }
        }
        throw std::runtime_error("Could not reserve a package staging directory.");
    }

    ~PendingArtifact() {
        std::error_code error;
        fs::remove(File(), error);
        fs::remove(directory_, error);
    }

    PendingArtifact(const PendingArtifact&) = delete;
    PendingArtifact& operator=(const PendingArtifact&) = delete;

    fs::path File() const { return directory_ / "download"; }

    void Protect() const {
#if !defined(_WIN32)
        fs::permissions(directory_, fs::perms::owner_all, fs::perm_options::replace);
#endif
    }

private:
    fs::path directory_;
};

bool SameArtifact(const fs::path& left, const fs::path& right, std::size_t size) {
    std::error_code error;
    if (!fs::is_regular_file(fs::symlink_status(right, error)) || error || fs::file_size(right, error) != size || error) return false;
    std::ifstream source(left, std::ios::binary), target(right, std::ios::binary);
    if (!source || !target) return false;
    std::array<char, 32768> expected{}, existing{};
    std::size_t remaining = size;
    while (remaining > 0) {
        const auto count = std::min(remaining, expected.size());
        const auto amount = static_cast<std::streamsize>(count);
        if (!source.read(expected.data(), amount) || !target.read(existing.data(), amount) ||
            !std::equal(expected.begin(), expected.begin() + count, existing.begin())) return false;
        remaining -= count;
    }
    return target.peek() == std::char_traits<char>::eof() && !target.bad();
}

} // namespace

std::string RegistryOrigin(std::string address) {
    if (address.size() > 290) throw std::invalid_argument("Enter a valid HTTPS package registry address.");
    if (!address.empty() && address.back() == '/') address.pop_back();
    constexpr std::string_view packageRoot = "/packages";
    if (address.size() >= packageRoot.size() &&
        std::string_view(address).substr(address.size() - packageRoot.size()) == packageRoot) {
        address.resize(address.size() - packageRoot.size());
    }
    if (address == "http://registry:8080") {
        const auto* enabled = std::getenv("CELESTIA_PACKAGE_REGISTRY_ALLOW_ISOLATED_HTTP");
        if (enabled && (std::string_view(enabled) == "1" || std::string_view(enabled) == "true")) return address;
        throw std::invalid_argument("The private HTTP registry requires the isolated package registry profile.");
    }
    static const std::regex pattern(R"(^https://[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?(?::([0-9]{1,5}))?$)");
    std::smatch match;
    if (!std::regex_match(address, match, pattern) || (match[1].matched &&
        (std::stoi(match[1].str()) == 0 || std::stoi(match[1].str()) > 65535))) {
        throw std::invalid_argument(address.empty() ? "Configure a package registry address." :
            "Use an HTTPS registry origin or the isolated network registry.");
    }
    return address;
}

Selection Select(const std::string& address, const std::string& name, const std::string& version,
                 const std::string& digest, const std::string& filename) {
    static const std::regex semver(R"(^[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*)?$)");
    static const std::regex packageName(R"(^[a-z0-9][a-z0-9.-]{0,79}$)");
    static const std::regex archiveName(R"(^[a-zA-Z0-9][a-zA-Z0-9._-]{0,109}\.(?:tar|tgz|zip)$)");
    if (name.size() > 80 || name.find("..") != std::string::npos || !std::regex_match(name, packageName) ||
        version.size() > 64 || !std::regex_match(version, semver)) {
        throw std::invalid_argument("Enter a registry package key and exact MAJOR.MINOR.PATCH[-prerelease] version.");
    }
    if (!filename.empty() && (filename.size() > 114 || filename.find("..") != std::string::npos || !std::regex_match(filename, archiveName))) {
        throw std::invalid_argument("Enter the archive filename published in the package manifest.");
    }
    if (digest.size() != 64 || !std::all_of(digest.begin(), digest.end(), [](char value) {
        return (value >= '0' && value <= '9') || (value >= 'a' && value <= 'f');
    })) throw std::invalid_argument("Provide the independently trusted lowercase SHA-256 digest.");
    const auto path = "/packages/" + name + "-" + version + (filename.empty() ? ".tgz" : "/" + filename);
    return {{RegistryOrigin(address), path, digest}, name, version, fs::path(path).extension().string()};
}

Artifact Acquire(Core::IVerifiedArtifactTransport& transport, const Selection& selection,
                 const fs::path& runtime) {
    if (runtime.empty()) throw std::runtime_error("The runtime directory is unavailable.");
    fs::create_directories(runtime);
    const auto cache = fs::canonical(runtime) / "packages";
    if (!fs::create_directory(cache) && !fs::is_directory(fs::symlink_status(cache))) {
        throw std::runtime_error("The package cache is not a local directory.");
    }
    PendingArtifact staged(cache);
    staged.Protect();
    std::ofstream output(staged.File(), std::ios::binary | std::ios::out);
    if (!output) throw std::runtime_error("Could not create a package staging file.");
    const auto result = transport.DownloadVerifiedArtifact(selection.request, [&](std::string_view chunk) {
        return static_cast<bool>(output.write(chunk.data(), static_cast<std::streamsize>(chunk.size())));
    });
    output.close();
    if (!result.verified || !output) throw std::runtime_error(result.error.empty() ? "The package could not be staged." : result.error);
    const auto destination = cache / (selection.request.expectedSha256 + selection.suffix);
#if !defined(_WIN32)
    fs::permissions(staged.File(), fs::perms::owner_read, fs::perm_options::replace);
#endif
    std::error_code error;
    fs::create_hard_link(staged.File(), destination, error);
    if (error && !SameArtifact(staged.File(), destination, result.bytes)) {
        throw std::runtime_error("Could not publish the verified package without replacing an existing file.");
    }
    return {destination, result.bytes};
}

} // namespace ContentForgePackages
