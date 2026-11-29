#pragma once

#include "ExtensionSpecific/IVerifiedArtifactTransport.h"
#include <filesystem>
#include <string>

namespace ContentForgePackages {

struct Selection {
    Core::VerifiedArtifactRequest request;
    std::string name;
    std::string version;
    std::string suffix;
};

struct Artifact {
    std::filesystem::path path;
    std::size_t bytes;
};

std::string RegistryOrigin(std::string address);
Selection Select(const std::string& address, const std::string& name, const std::string& version,
                 const std::string& digest, const std::string& filename = {});
Artifact Acquire(Core::IVerifiedArtifactTransport& transport, const Selection& selection,
                 const std::filesystem::path& runtime);

} // namespace ContentForgePackages
