#include "RegistryArtifacts.h"
#include "json.hpp"

#include <chrono>
#include <fstream>
#include <iostream>
#include <stdexcept>

namespace {
namespace fs = std::filesystem;
using Json = nlohmann::json;
constexpr auto Version = "0.1.0-dev.4";
constexpr auto Digest = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad";

void Require(bool condition, const char* reason) {
    if (!condition) throw std::runtime_error(reason);
}

struct Fixture {
    Fixture()
        : path(fs::temp_directory_path() / ("celestia-cdn-test-" +
               std::to_string(std::chrono::steady_clock::now().time_since_epoch().count()))) {
        Require(fs::create_directory(path), "Could not create a disposable registry directory.");
    }
    ~Fixture() {
        std::error_code ignored;
        fs::remove_all(path, ignored);
    }
    const fs::path path;
};

void Write(const fs::path& path, const std::string& content) {
    std::ofstream output(path, std::ios::binary);
    output << content;
    output.close();
    Require(output.good(), "Could not write verification fixture.");
}

template <typename Operation>
void Rejected(Operation verify) {
    try {
        verify();
    } catch (const std::runtime_error&) {
        return;
    }
    throw std::runtime_error("An invalid registry artifact was accepted.");
}

void Run() {
    const Fixture fixture;
    const auto package = fixture.path / "packages" / (std::string("world-api-") + Version);
    const auto manifest = package / "manifest.json";
    const auto checksum = package / "runtime.tar.sha256";
    const auto archive = package / "runtime.tar";
    Require(!NovaCDN::IsRegistryDirectoryAvailable(fixture.path), "A missing packages directory was accepted.");
    Require(fs::create_directories(package), "Could not create a disposable package directory.");
    Require(NovaCDN::IsRegistryDirectoryAvailable(fixture.path), "A local packages directory was rejected.");
    const Json metadata{{"schemaVersion", 1}, {"kind", "docker-image-archive"},
        {"channel", "development"}, {"packageId", "net.epicnova.world-api"}, {"version", Version},
        {"image", std::string("infrastructureboot/world-api:") + Version},
        {"imageId", "sha256:" + std::string(64, '0')}, {"platform", "linux/amd64"},
        {"archive", {{"name", "runtime.tar"}, {"size", 3}, {"sha256", Digest}}}};
    Write(manifest, metadata.dump());
    Write(checksum, std::string(Digest) + "  runtime.tar\n");
    Write(archive, "abc");

    const auto verify = [&](std::string_view expected = {}) {
        return NovaCDN::VerifyRegistryArtifact(fixture.path, "world-api", Version, expected);
    };
    const auto result = verify();
    Require(result.bytes == 3 && result.sha256 == Digest && !result.digestPinned &&
        result.packageId == "net.epicnova.world-api" && result.filename == "runtime.tar", "Incorrect verification result.");
    Require(verify(Digest).digestPinned, "An explicitly trusted digest was not recorded.");
    Rejected([&] { verify(std::string(64, '1')); });
    Rejected([&] { NovaCDN::VerifyRegistryArtifact(fixture.path, "world-api", "latest"); });

    Write(archive, "abd");
    Rejected(verify);
    Write(archive, "abcd");
    Rejected(verify);
    Write(archive, "abc");
    Write(checksum, std::string(Digest) + "  wrong-file.tar\n");
    Rejected(verify);
    Write(checksum, std::string(Digest) + "  runtime.tar\n");

    auto unexpected = metadata;
    unexpected["channel"] = "stable";
    Write(manifest, unexpected.dump());
    Rejected(verify);
    unexpected = metadata;
    unexpected["archive"]["name"] = "../runtime.tar";
    Write(manifest, unexpected.dump());
    Rejected(verify);
    Write(manifest, "{\"schemaVersion\":1," + metadata.dump().substr(1));
    Rejected(verify);
    Write(manifest, std::string(16 * 1024 + 1, ' '));
    Rejected(verify);
    Write(manifest, metadata.dump());

#ifndef _WIN32
    const auto alternate = fixture.path / "alternate.tar";
    Write(alternate, "abc");
    fs::remove(archive);
    fs::create_symlink(alternate, archive);
    Rejected(verify);
#endif
}
} // namespace

int main(int argc, const char* argv[]) {
    try {
        if (argc == 4) {
            const auto artifact = NovaCDN::VerifyRegistryArtifact(argv[1], argv[2], argv[3]);
            std::cout << artifact.version << ' ' << artifact.bytes << ' ' << artifact.sha256 << '\n';
        } else {
            Run();
        }
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
