// ContentForge cache for the empty daemon. The authenticated HTTPS adapter supplies
// a byte stream on stdin. Credentials never cross this process boundary.
#include "ArtifactRegistry.h"

#include <openssl/evp.h>
#include <array>
#include <iostream>
#include <memory>

class AuthenticatedStream final : public Core::IVerifiedArtifactTransport {
public:
    Core::VerifiedArtifactResult DownloadVerifiedArtifact(
            const Core::VerifiedArtifactRequest& request, const Receiver& receiver) override {
        std::unique_ptr<EVP_MD_CTX, decltype(&EVP_MD_CTX_free)> hash(EVP_MD_CTX_new(), EVP_MD_CTX_free);
        if (!hash || EVP_DigestInit_ex(hash.get(), EVP_sha256(), nullptr) != 1) return {};
        std::array<char, 65536> bytes{};
        std::size_t count = 0;
        while (std::cin.read(bytes.data(), bytes.size()) || std::cin.gcount()) {
            const auto n = static_cast<std::size_t>(std::cin.gcount());
            count += n;
            if (count > 512u * 1024u * 1024u || EVP_DigestUpdate(hash.get(), bytes.data(), n) != 1
                || !receiver({bytes.data(), n})) return {};
        }
        std::array<unsigned char, EVP_MAX_MD_SIZE> digest{};
        unsigned len = 0;
        if (!std::cin.eof() || !count || EVP_DigestFinal_ex(hash.get(), digest.data(), &len) != 1 || len != 32)
            return {};
        constexpr char hex[] = "0123456789abcdef";
        std::string actual;
        for (unsigned i = 0; i < len; ++i) {
            actual += hex[digest[i] >> 4];
            actual += hex[digest[i] & 15];
        }
        return {actual == request.expectedSha256, count, {}};
    }
};

int main(int argc, char** argv) {
    if (argc != 6) return 2;
    try {
        AuthenticatedStream stream;
        const auto selection = ContentForgePackages::Select(argv[1], argv[2], argv[3], argv[4], "package.zip");
        ContentForgePackages::Acquire(stream, selection, argv[5]);
        return 0;
    } catch (const std::exception&) {
        std::cerr << "ContentForge rejected the package stream\n";
        return 1;
    }
}
