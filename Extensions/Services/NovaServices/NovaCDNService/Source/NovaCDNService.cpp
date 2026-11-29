#include "NovaCDNService.h"

#include "CdnRuntime.h"
#include "RegistryArtifacts.h"
#include "Core/ProgressTracker.h"
#include "json.hpp"

#include <cstdlib>
#include <iostream>
#include <optional>
#include <stdexcept>

namespace {
constexpr auto ExtensionId = "novacdnservice";
constexpr auto StatusFlag = "cdn-registry-status";
constexpr auto VerifyFlag = "cdn-verify-package";
constexpr auto VersionFlag = "cdn-package-version";
constexpr auto DigestFlag = "cdn-expected-sha256";

std::filesystem::path RegistryRoot() {
#ifdef _WIN32
    const auto* root = _wgetenv(L"CELESTIA_REGISTRY_ARTIFACT_DIRECTORY");
#else
    const auto* root = std::getenv("CELESTIA_REGISTRY_ARTIFACT_DIRECTORY");
#endif
    return root ? std::filesystem::path(root) : std::filesystem::path();
}

Core::NovaHealthSnapshot RegistryHealth() {
    const auto root = RegistryRoot();
    if (root.empty()) return {"unknown", "Local registry artifact directory is unconfigured.", ""};
    if (!NovaCDN::IsRegistryDirectoryAvailable(root)) {
        return {"degraded", "Local registry packages directory is unavailable.", ""};
    }
    return {"healthy", "Local registry packages directory is accessible.", ""};
}

void Report(const std::string& summary, bool failed) {
    Core::ProgressTracker::Publish({"registry-artifacts", ExtensionId, summary, 100, false, failed});
}

struct Request {
    bool status = false;
    std::optional<std::string> packageKey;
    std::optional<std::string> version;
    std::optional<std::string> digest;
};

Request ParseRequest(const std::vector<Core::FExtensionCliArg>& args) {
    Request request;
    for (const auto& arg : args) {
        if (arg.Flag == StatusFlag && !request.status) {
            request.status = true;
        } else if (arg.Flag == VerifyFlag && !request.packageKey && !arg.Value.empty()) {
            request.packageKey = arg.Value;
        } else if (arg.Flag == VersionFlag && !request.version && !arg.Value.empty()) {
            request.version = arg.Value;
        } else if (arg.Flag == DigestFlag && !request.digest && !arg.Value.empty()) {
            request.digest = arg.Value;
        } else {
            throw std::runtime_error("Supply one registry operation and at most one expected digest.");
        }
    }
    if (request.status ? request.packageKey || request.version || request.digest : !request.packageKey || !request.version) {
        throw std::runtime_error("Supply --cdn-registry-status or --cdn-verify-package KEY --cdn-package-version VERSION.");
    }
    return request;
}
} // namespace

NovaCDNServiceModule::NovaCDNServiceModule() = default;
NovaCDNServiceModule::~NovaCDNServiceModule() = default;

void NovaCDNServiceModule::StartupModule() {
    if (!Runtime_) Runtime_ = NovaCDN::StartCdnRuntime();
}
void NovaCDNServiceModule::ShutdownModule() { Runtime_.reset(); }

std::vector<Core::FExtensionCliArgDescriptor> NovaCDNServiceModule::GetCliArgDescriptors() const {
    return {
        {StatusFlag, "Inspect the configured local registry artifact directory.", false},
        {VerifyFlag, "Verify a local package using its registry directory key.", true},
        {VersionFlag, "Select the exact published package version.", true},
        {DigestFlag, "Pin the expected SHA-256 when verifying a development package.", true},
    };
}

void NovaCDNServiceModule::ApplyCliArgs(const std::vector<Core::FExtensionCliArg>& args) {
    try {
        const auto request = ParseRequest(args);
        if (request.status) {
            const auto health = RegistryHealth();
            std::cout << nlohmann::json{{"status", health.status}, {"summary", health.summary}}.dump() << '\n';
            Report(health.summary, health.status != "healthy");
            return;
        }
        const auto artifact = NovaCDN::VerifyRegistryArtifact(RegistryRoot(), *request.packageKey, *request.version, request.digest.value_or(""));
        std::cout << nlohmann::json{{"verified", true}, {"package_id", artifact.packageId}, {"archive", artifact.filename},
            {"channel", "development"}, {"version", artifact.version}, {"image", artifact.image},
            {"manifest_image_id", artifact.imageId}, {"platform", artifact.platform}, {"bytes", artifact.bytes},
            {"sha256", artifact.sha256}, {"digest_pinned", artifact.digestPinned}}.dump() << '\n';
        Report("Registry development archive checksum verified.", false);
    } catch (const std::filesystem::filesystem_error&) {
        constexpr auto message = "Registry artifact path could not be opened.";
        std::cout << nlohmann::json{{"verified", false}, {"error", message}}.dump() << '\n';
        Report(message, true);
    } catch (const std::runtime_error& error) {
        std::cout << nlohmann::json{{"verified", false}, {"error", error.what()}}.dump() << '\n';
        Report(error.what(), true);
    }
}

Core::NovaCapabilityDescriptor NovaCDNServiceModule::GetCapabilityDescriptor() const {
    Core::NovaCapabilityDescriptor descriptor;
    descriptor.providerId = ExtensionId;
    descriptor.displayName = "Local package registry";
    descriptor.description = "Read-only registry artifact directory status and development archive integrity.";
    descriptor.serviceCapabilities = {"cdn.registry.status.read", "cdn.registry.package.verify"};
    if (Runtime_ && Runtime_->IsReady()) {
        descriptor.serviceCapabilities.push_back("cdn.content.resolve");
        descriptor.serviceCapabilities.push_back("cdn.content.read");
        descriptor.serviceCapabilities.push_back("cdn.assets.browse");
        descriptor.serviceCapabilities.push_back("cdn.assets.list");
        descriptor.healthEndpoints = {"/v1/cdn/status"};
    }
    return descriptor;
}

Core::NovaHealthSnapshot NovaCDNServiceModule::GetHealthSnapshot() const {
    if (!Runtime_) return RegistryHealth();
    return Runtime_->IsReady() ? Core::NovaHealthSnapshot{"healthy", "Native CDN is serving the pinned publication.", ""}
        : Core::NovaHealthSnapshot{"degraded", "Native CDN is unavailable.", ""};
}
