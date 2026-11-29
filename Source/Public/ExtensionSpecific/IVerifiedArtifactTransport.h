#pragma once

#include <cstddef>
#include <functional>
#include <string>
#include <string_view>

namespace Core {

struct VerifiedArtifactRequest {
    std::string registryOrigin;
    std::string packagePath;
    std::string expectedSha256;
};

struct VerifiedArtifactResult {
    bool verified = false;
    std::size_t bytes = 0;
    std::string error;
};

class IVerifiedArtifactTransport {
public:
    using Receiver = std::function<bool(std::string_view)>;
    virtual ~IVerifiedArtifactTransport() = default;

    // Receiver writes only to private staging. Bytes become trusted after a verified result.
    virtual VerifiedArtifactResult DownloadVerifiedArtifact(const VerifiedArtifactRequest& request,
                                                           const Receiver& receiver) = 0;
};

} // namespace Core
