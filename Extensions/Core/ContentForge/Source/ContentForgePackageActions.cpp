#include "ContentForge.h"
#include "ArtifactRegistry.h"

#include "Core/ExtensionRegistry.h"
#include "Core/ProgressTracker.h"
#include "json.hpp"

#include <cstdlib>
#include <iostream>
#include <stdexcept>

namespace {
constexpr auto Extension = "contentforge";
constexpr auto Fetch = "package-fetch";
constexpr auto Registry = "package-registry-url";
constexpr auto Name = "package-name";
constexpr auto Version = "package-version";
constexpr auto Digest = "package-sha256";
constexpr auto Filename = "package-file";
constexpr auto SaveAddressAction = "contentforge.package.use-registry";
constexpr auto FetchAction = "contentforge.package.fetch";
constexpr auto AddressField = "package_registry";
constexpr auto StatusKey = "contentforge.package.status";

std::string Context(const Core::CanvasMenuActionRequest& request, const char* field) {
    const auto value = request.ContextValues.find(field);
    return value == request.ContextValues.end() ? std::string{} : value->second;
}

Core::IVerifiedArtifactTransport* Transport() {
    return dynamic_cast<Core::IVerifiedArtifactTransport*>(
        Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance("novahttptransportservice"));
}

void Progress(const std::string& phase, int percent, bool active, bool failed) {
    Core::ProgressTracker::Publish({"package-acquisition", Extension, phase, percent, active, failed});
}
} // namespace

void ContentForgeModule::InitializePackageRegistry() {
    std::scoped_lock lock(PackageMutex_);
    PackageStopping_ = false;
    PackageRegistry_.clear();
    const auto* configured = std::getenv("CELESTIA_PACKAGE_REGISTRY_URL");
    if (!configured || !*configured) {
        PackageStatus_ = "Enter a package registry address.";
        return;
    }
    try {
        PackageRegistry_ = ContentForgePackages::RegistryOrigin(configured);
        PackageStatus_ = "Configured registry: " + PackageRegistry_;
    } catch (const std::exception& error) {
        PackageStatus_ = error.what();
    }
}

void ContentForgeModule::StopPackageWork() {
    std::thread worker;
    {
        std::scoped_lock lock(PackageMutex_);
        PackageStopping_ = true;
        worker.swap(PackageWorker_);
    }
    if (worker.joinable()) worker.join();
}

std::vector<Core::FExtensionCliArgDescriptor> ContentForgeModule::GetCliArgDescriptors() const {
    return {
        {Registry, "Select a package registry origin instead of the configured network registry.", true},
        {Name, "Exact registry package name, for example epic-nova-core.", true},
        {Version, "Exact package version, for example 0.2.2.", true},
        {Digest, "Independently trusted SHA-256 of the requested artifact.", true},
        {Filename, "Archive filename from the package manifest for a versioned registry directory.", true},
        {Fetch, "Fetch and verify one package without executing or extracting it.", false},
    };
}

void ContentForgeModule::ApplyCliArgs(const std::vector<Core::FExtensionCliArg>& args) {
    if (args.empty()) return;
    try {
        std::map<std::string, std::string> flags;
        for (const auto& arg : args) {
            if (!flags.emplace(arg.Flag, arg.Value).second) throw std::invalid_argument("Each package option may be supplied once.");
        }
        std::string address;
        {
            std::scoped_lock lock(PackageMutex_);
            address = PackageRegistry_;
        }
        if (const auto item = flags.find(Registry); item != flags.end()) {
            address = ContentForgePackages::RegistryOrigin(item->second);
            std::scoped_lock lock(PackageMutex_);
            PackageRegistry_ = address;
            PackageStatus_ = "Configured registry: " + PackageRegistry_;
        }
        if (!flags.count(Fetch)) {
            if (flags.size() == 1 && flags.count(Registry)) return;
            throw std::invalid_argument("Use --package-fetch with --package-name, --package-version and --package-sha256.");
        }
        if (!flags.count(Name) || !flags.count(Version) || !flags.count(Digest)) {
            throw std::invalid_argument("Use --package-fetch with --package-name, --package-version and --package-sha256.");
        }
        const auto file = flags.find(Filename);
        if (file != flags.end() && file->second.empty()) throw std::invalid_argument("Supply an archive filename for --package-file.");
        const auto selection = ContentForgePackages::Select(address, flags.at(Name), flags.at(Version), flags.at(Digest),
            file == flags.end() ? std::string{} : file->second);
        auto* transport = Transport();
        if (!transport) throw std::runtime_error("Verified artifact transport is unavailable.");
        Progress("Fetching package", 15, true, false);
        const auto artifact = ContentForgePackages::Acquire(*transport, selection, PackageRuntimeRoot_);
        std::cout << nlohmann::json{{"verified", true}, {"name", selection.name}, {"version", selection.version},
            {"sha256", selection.request.expectedSha256}, {"bytes", artifact.bytes}, {"path", artifact.path.u8string()}}.dump() << '\n';
        Progress("Verified package cached", 100, false, false);
    } catch (const std::exception& error) {
        std::cout << nlohmann::json{{"verified", false}, {"error", error.what()}}.dump(-1, ' ', false,
            nlohmann::json::error_handler_t::replace) << '\n';
        Progress("Package acquisition failed", 100, false, true);
    }
}

Core::CanvasMenuActionResult ContentForgeModule::OnMenuAction(const Core::CanvasMenuActionRequest& request) {
    Core::CanvasMenuActionResult result;
    try {
        if (request.ActionId != SaveAddressAction && request.ActionId != FetchAction) {
            throw std::invalid_argument("Unknown ContentForge package action.");
        }
        std::unique_lock lock(PackageMutex_);
        if (PackageStopping_) throw std::runtime_error("ContentForge is shutting down.");
        auto address = Context(request, AddressField);
        address = ContentForgePackages::RegistryOrigin(address.empty() ? PackageRegistry_ : address);
        if (request.ActionId == SaveAddressAction) {
            PackageRegistry_ = address;
            PackageStatus_ = "Configured registry: " + PackageRegistry_;
        } else {
            if (PackageBusy_) throw std::runtime_error("A package download is already in progress.");
            auto selection = ContentForgePackages::Select(address, Context(request, "package_name"),
                Context(request, "package_version"), Context(request, "package_sha256"), Context(request, "package_file"));
            auto* transport = Transport();
            if (!transport) throw std::runtime_error("Verified artifact transport is unavailable.");
            if (PackageWorker_.joinable()) PackageWorker_.join();
            PackageStatus_ = "Fetching " + selection.name + " " + selection.version + " …";
            PackageWorker_ = std::thread([this, transport, selection = std::move(selection)] {
                std::string summary;
                bool failed = false;
                try {
                    Progress("Fetching package", 15, true, false);
                    const auto artifact = ContentForgePackages::Acquire(*transport, selection, PackageRuntimeRoot_);
                    summary = "Verified " + std::to_string(artifact.bytes) + " bytes\n" + artifact.path.u8string();
                } catch (const std::exception& error) {
                    failed = true;
                    summary = error.what();
                }
                try { Progress(failed ? "Package acquisition failed" : "Verified package cached", 100, false, failed); }
                catch (const std::exception&) {}
                std::scoped_lock completed(PackageMutex_);
                PackageStatus_ = std::move(summary);
                PackageBusy_ = false;
            });
            PackageBusy_ = true;
        }
        result.ConfigUpdates[AddressField] = address;
    } catch (const std::exception& error) {
        result.Success = false;
        result.ErrorMessage = error.what();
    }
    return result;
}

bool ContentForgeModule::ReadCanvasLiveField(const std::string& key, std::string& value) const {
    if (key != StatusKey) return false;
    std::scoped_lock lock(PackageMutex_);
    value = PackageStatus_;
    return true;
}
