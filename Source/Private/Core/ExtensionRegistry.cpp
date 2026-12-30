#include "Core/ExtensionRegistry.h"
#include <array>
#include <cctype>
#include <filesystem>
#include <functional>
#include <unordered_set>
#include <algorithm>
#include <chrono>
#include <ctime>
#include <iomanip>
#include <sstream>
#include "Core/SharedLibrary.h"
#include "Core/NovaLog.h"
#include "Core/NovaFileOperations.h"
#include "json.hpp"
#include "Utils/CommandLineParsing.h"
#include "ExtensionSpecific/IExtensionCliProvider.h"

#ifndef _WIN32
#include <cerrno>
#include <unistd.h>
#endif

using namespace Core;
namespace fs = std::filesystem;
using json = nlohmann::json;

namespace {

bool IsBelow(const fs::path& root, const fs::path& path) {
    if (root.empty() || path.empty()) return false;
    const auto match = std::mismatch(root.begin(), root.end(), path.begin(), path.end());
    return match.first == root.end() && match.second != path.end();
}

bool CanReadTrustedPath(const fs::path& path, bool serviceMode) {
#ifndef _WIN32
    if (serviceMode) {
        if (getuid() != geteuid() || getgid() != getegid()) return false;
        auto current = path;
        for (;;) {
            if (access(current.c_str(), W_OK) == 0 || (errno != EACCES && errno != EROFS)) return false;
            const auto parent = current.parent_path();
            if (parent == current) break;
            current = parent;
        }
    }
#else
    (void)path;
    (void)serviceMode;
#endif
    return true;
}

fs::path TrustedFile(const fs::path& file, const fs::path& root, bool serviceMode) {
    if (!IsBelow(root, file)) return {};
    std::error_code error;
    const auto resolved = fs::canonical(file, error);
    if (error || !IsBelow(root, resolved) || !fs::is_regular_file(resolved, error)
        || !CanReadTrustedPath(file.parent_path(), serviceMode) || !CanReadTrustedPath(resolved, serviceMode)) {
        return {};
    }
    return resolved;
}

bool ValidLibraryName(const std::string& name) {
    return !name.empty() && name.size() <= 255 && name.front() != '.'
        && name.find_first_not_of("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.+-") == std::string::npos;
}

std::array<std::string, 3> LibraryNames(const std::string& filename) {
    auto stem = fs::path(filename).stem().string();
#ifdef _WIN32
    const std::string suffix = ".dll";
    if (stem.compare(0, 3, "lib") == 0 && stem.size() > 3) stem.erase(0, 3);
#elif defined(__APPLE__)
    const std::string suffix = ".dylib";
    // Packaged descriptors also carry the Linux filename. Prefer the
    // matching native client build before probing that fallback on macOS.
    if (fs::path(filename).extension() == ".so") {
        return {stem + "-" BUILD_CONFIGURATION + suffix, stem + suffix, filename};
    }
#else
    const std::string suffix = ".so";
#endif
    return {filename, stem + "-" BUILD_CONFIGURATION + suffix, stem + suffix};
}

fs::path FindLibrary(const fs::path& root, const std::array<std::string, 3>& names, bool recursive, bool serviceMode) {
    for (const auto& name : names) {
        if (!SharedLibrary::IsLibraryFile(name)) continue;
        const auto direct = TrustedFile(root / name, root, serviceMode);
        if (!direct.empty() && SharedLibrary::IsLibraryFile(direct.string())) return direct;
        if (!recursive) continue;

        auto matches = Core::FileOperations::NovaFileOperations::FindFiles(root.string(), name, true);
        std::sort(matches.begin(), matches.end());
        for (const auto& path : matches) {
            const auto library = TrustedFile(path, root, serviceMode);
            if (!library.empty() && SharedLibrary::IsLibraryFile(library.string())) return library;
        }
    }
    return {};
}

static std::string NowUtcIso8601() {
    const auto now = std::chrono::system_clock::now();
    const std::time_t tt = std::chrono::system_clock::to_time_t(now);
    std::tm gmt{};
#if defined(_WIN32)
    gmtime_s(&gmt, &tt);
#else
    gmt = *std::gmtime(&tt);
#endif
    std::ostringstream oss;
    oss << std::put_time(&gmt, "%Y-%m-%dT%H:%M:%SZ");
    return oss.str();
}

} // namespace

static ExtensionDescriptor ParseDescriptorFile(const fs::path& path) {
    ExtensionDescriptor desc;
    try {
        std::string body = Core::FileOperations::NovaFileOperations::ReadTextFile(path.string());
        if (body.empty()) {
            NOVA_LOG(("ExtensionRegistry: empty descriptor " + path.string()).c_str(), LogType::Warning);
            return desc;
        }

        json parsed = json::parse(body);
        desc.id = parsed.value("id", "");
        desc.name = parsed.value("name", "");
        desc.description = parsed.value("description", "");
        desc.longDescription = parsed.value("longDescription", "");
        desc.file = parsed.value("file", "");
        desc.version = parsed.value("version", "");
        desc.autostart = parsed.value("autostart", true);
        desc.startupDelayMs = parsed.value("startupDelayMs", 0);

        auto parseStringArray = [&](const char* key, std::vector<std::string>& out) {
            if (!parsed.contains(key) || !parsed[key].is_array()) {
                return;
            }
            for (const auto& item : parsed[key]) {
                if (!item.is_string()) {
                    continue;
                }
                std::string value = item.get<std::string>();
                if (!value.empty()) {
                    out.push_back(value);
                }
            }
        };

        parseStringArray("dependencies", desc.dependencies);
        parseStringArray("extensionDependencies", desc.extensionDependencies);
        parseStringArray("publicIncludePaths", desc.publicIncludePaths);
    } catch (const std::exception& e) {
        NOVA_LOG(("ExtensionRegistry: failed to parse descriptor " + path.string() + ": " + e.what()).c_str(), LogType::Error);
    }
    return desc;
}

ExtensionRegistry& ExtensionRegistry::Instance() {
    static ExtensionRegistry inst;
    return inst;
}

int ExtensionRegistry::Discover(const std::string& extensionsDir, bool serviceMode) {
    int count = 0;
    try {
        serviceMode_ = serviceMode;
        const auto requested = fs::absolute(extensionsDir).lexically_normal();
        std::error_code error;
        runtimeRoot_ = fs::canonical(requested.parent_path(), error);
        extensionsRoot_ = error ? fs::path{} : fs::canonical(requested, error);
        if (error || !IsBelow(runtimeRoot_, extensionsRoot_) || !fs::is_directory(extensionsRoot_, error)
            || !CanReadTrustedPath(extensionsRoot_, serviceMode_)) {
            runtimeRoot_.clear();
            extensionsRoot_.clear();
            NOVA_LOG("ExtensionRegistry: extensions directory is missing or untrusted.", LogType::Warning);
            return 0;
        }

        const auto files = Core::FileOperations::NovaFileOperations::FindFiles(extensionsRoot_.string(), "*.json", true);
        for (const auto& file : files) {
            std::string lowerFile = fs::path(file).lexically_relative(extensionsRoot_).generic_string();
            std::transform(lowerFile.begin(), lowerFile.end(), lowerFile.begin(),
                [](unsigned char character) { return static_cast<char>(std::tolower(character)); });
            if (lowerFile.find("intermediate") != std::string::npos ||
                lowerFile.find("menudefinitions") != std::string::npos ||
                lowerFile.find(".schema.json") != std::string::npos ||
                lowerFile.find(".example.json") != std::string::npos) {
                continue;
            }
            if (RegisterDescriptor(file)) ++count;
        }
    } catch (const std::exception& error) {
        NOVA_LOG(("ExtensionRegistry: discovery failed: " + std::string(error.what())).c_str(), LogType::Error);
    }
    return count;
}

bool ExtensionRegistry::RegisterDescriptor(const std::string& descriptorPath) {
    const auto descriptor = TrustedFile(descriptorPath, extensionsRoot_, serviceMode_);
    if (descriptor.empty()) return false;

    const auto desc = ParseDescriptorFile(descriptor);
    if (desc.id.empty() || !ValidLibraryName(desc.file) || FindEntry(desc.id)) return false;

    const auto names = LibraryNames(desc.file);
    const auto directory = descriptor.parent_path();
    const auto localBinaries = directory / "Binaries";
    const auto sharedBinaries = runtimeRoot_ / "Binaries";
    const std::array<fs::path, 3> searchPaths{directory, localBinaries, sharedBinaries};
    for (const auto& searchPath : searchPaths) {
        std::error_code error;
        const auto root = fs::canonical(searchPath, error);
        if (error || !IsBelow(runtimeRoot_, root) || !fs::is_directory(root, error)
            || (searchPath == localBinaries && !IsBelow(directory, root))
            || (searchPath == sharedBinaries && root != sharedBinaries)
            || !CanReadTrustedPath(root, serviceMode_)) {
            continue;
        }
        const auto library = FindLibrary(root, names, searchPath != directory, serviceMode_);
        if (library.empty()) continue;

        auto entry = std::make_unique<Entry>();
        entry->desc = desc;
        entry->descriptorPath = descriptor.string();
        entry->libFullPath = library.string();
        entry->libraryRoot = root;
        entries_.push_back(std::move(entry));
        return true;
    }

    NOVA_LOG(("ExtensionRegistry: cannot locate trusted library for '" + desc.id + "'").c_str(), LogType::Error);
    return false;
}

ExtensionRegistry::Entry* ExtensionRegistry::FindEntry(const std::string& id) {
    for (auto& e : entries_) {
        if (e && e->desc.id == id) return e.get();
    }
    return nullptr;
}

std::vector<ExtensionDescriptor> ExtensionRegistry::ListExtensionDescriptors() const {
    std::vector<ExtensionDescriptor> out;
    for (auto& e : entries_) if (e) out.push_back(e->desc);
    return out;
}

bool ExtensionRegistry::HasExtension(const std::string& id) const {
    for (auto& e : entries_) if (e && e->desc.id == id) return true;
    return false;
}

const ExtensionDescriptor* ExtensionRegistry::GetExtensionDescriptor(const std::string& id) const {
    for (auto& e : entries_) if (e && e->desc.id == id) return &e->desc;
    return nullptr;
}

std::string ExtensionRegistry::GetExtensionDescriptorPath(const std::string& id) const {
    for (const auto& e : entries_) {
        if (e && e->desc.id == id) {
            return e->descriptorPath;
        }
    }
    return "";
}

IExtensionInterface* ExtensionRegistry::GetLoadedExtensionInstance(const std::string& id) const {
    for (const auto& e : entries_) {
        if (!e || e->desc.id != id) {
            continue;
        }
        if (e->state != Entry::Loaded || !e->loadedModule) {
            return nullptr;
        }
        return e->loadedModule->instance;
    }
    return nullptr;
}

void* ExtensionRegistry::GetLoadedExtensionSymbol(const std::string& id, const std::string& symbolName) const {
    if (id.empty() || symbolName.empty()) {
        return nullptr;
    }

    for (const auto& e : entries_) {
        if (!e || e->desc.id != id) {
            continue;
        }

        if (e->state != Entry::Loaded || !e->loadedModule || !e->loadedModule->lib) {
            return nullptr;
        }

        return e->loadedModule->lib->GetSymbol(symbolName);
    }

    return nullptr;
}

bool ExtensionRegistry::IsExtensionLoaded(const std::string& id) const {
    for (const auto& e : entries_) {
        if (e && e->desc.id == id) return e->state == Entry::Loaded;
    }
    return false;
}

std::vector<ExtensionStatusSnapshot> ExtensionRegistry::BuildExtensionStatusSnapshot() const {
    std::vector<ExtensionStatusSnapshot> out;
    out.reserve(entries_.size());

    for (const auto& e : entries_) {
        if (!e) {
            continue;
        }

        ExtensionStatusSnapshot snap;
        snap.id = e->desc.id;
        snap.name = e->desc.name;
        snap.description = e->desc.description;
        snap.version = e->desc.version;
        snap.descriptorPath = e->descriptorPath;
        snap.loaded = e->state == Entry::Loaded;
        snap.exposesCapabilityProvider = false;

        if (snap.loaded && e->loadedModule && e->loadedModule->instance) {
            auto* provider = dynamic_cast<INovaCapabilityProvider*>(e->loadedModule->instance);
            if (provider) {
                snap.exposesCapabilityProvider = true;
                try {
                    const NovaHealthSnapshot health = provider->GetHealthSnapshot();
                    snap.healthStatus = health.status;
                    snap.healthSummary = health.summary;
                    snap.healthUpdatedAtUtc = health.updatedAtUtc;
                } catch (const std::exception& ex) {
                    NOVA_LOG(("ExtensionRegistry: health snapshot query failed for '" + e->desc.id + "': " + ex.what()).c_str(), LogType::Warning);
                } catch (...) {
                    NOVA_LOG(("ExtensionRegistry: health snapshot query failed for '" + e->desc.id + "' due to unknown exception").c_str(), LogType::Warning);
                }
            }
        }

        if (snap.healthStatus.empty()) {
            snap.healthStatus = snap.loaded ? "unknown" : "unloaded";
        }

        if (snap.healthUpdatedAtUtc.empty()) {
            snap.healthUpdatedAtUtc = NowUtcIso8601();
        }

        out.push_back(std::move(snap));
    }

    std::sort(out.begin(), out.end(), [](const ExtensionStatusSnapshot& a, const ExtensionStatusSnapshot& b) {
        if (a.name == b.name) {
            return a.id < b.id;
        }
        return a.name < b.name;
    });

    return out;
}

std::string ExtensionRegistry::BuildExtensionStatusSnapshotJson() const {
    json root;
    root["generatedAtUtc"] = NowUtcIso8601();

    const auto snapshot = BuildExtensionStatusSnapshot();
    json extArray = json::array();

    int loadedCount = 0;
    int providerCount = 0;

    for (const auto& e : snapshot) {
        if (e.loaded) {
            ++loadedCount;
        }
        if (e.exposesCapabilityProvider) {
            ++providerCount;
        }

        json item;
        item["id"] = e.id;
        item["name"] = e.name;
        item["description"] = e.description;
        item["version"] = e.version;
        item["descriptorPath"] = e.descriptorPath;
        item["loaded"] = e.loaded;
        item["exposesCapabilityProvider"] = e.exposesCapabilityProvider;
        item["health"] = {
            {"status", e.healthStatus},
            {"summary", e.healthSummary},
            {"updatedAtUtc", e.healthUpdatedAtUtc}
        };
        extArray.push_back(std::move(item));
    }

    root["summary"] = {
        {"totalExtensions", static_cast<int>(snapshot.size())},
        {"loadedExtensions", loadedCount},
        {"capabilityProviders", providerCount}
    };
    root["extensions"] = std::move(extArray);

    return root.dump(2);
}

bool ExtensionRegistry::LoadExtensionById(const std::string& id) {
    std::unordered_set<std::string> loadingStack;

    std::function<bool(const std::string&)> loadById = [&](const std::string& extensionId) -> bool {
        auto ent = FindEntry(extensionId);
        if (!ent) {
            NOVA_LOG(("ExtensionRegistry: extension '" + extensionId + "' is not registered").c_str(), LogType::Error);
            return false;
        }

        if (ent->state == Entry::Loaded) {
            return true;
        }

        if (loadingStack.find(extensionId) != loadingStack.end()) {
            NOVA_LOG(("ExtensionRegistry: circular dependency detected while loading '" + extensionId + "'").c_str(), LogType::Error);
            ent->state = Entry::Failed;
            return false;
        }

        loadingStack.insert(extensionId);

        for (const auto& dependencyId : ent->desc.dependencies) {
            if (dependencyId.empty()) {
                continue;
            }
            if (dependencyId == extensionId) {
                NOVA_LOG(("ExtensionRegistry: extension '" + extensionId + "' cannot depend on itself").c_str(), LogType::Error);
                ent->state = Entry::Failed;
                loadingStack.erase(extensionId);
                return false;
            }
            if (!HasExtension(dependencyId)) {
                NOVA_LOG(("ExtensionRegistry: missing dependency '" + dependencyId + "' required by '" + extensionId + "'").c_str(), LogType::Error);
                ent->state = Entry::Failed;
                loadingStack.erase(extensionId);
                return false;
            }
            if (!loadById(dependencyId)) {
                NOVA_LOG(("ExtensionRegistry: failed to load dependency '" + dependencyId + "' required by '" + extensionId + "'").c_str(), LogType::Error);
                ent->state = Entry::Failed;
                loadingStack.erase(extensionId);
                return false;
            }
        }

        // Resolve runtime extensionDependencies declared by this descriptor or
        // by a content pack injected via ContentForge. These follow the same
        // topological rule as regular dependencies: ExtC loads before ExtB
        // loads before ExtA. Credentials for backing services (e.g. RabbitMQ)
        // are always sourced via KeyForge after the dependency is loaded.
        for (const auto& depId : ent->desc.extensionDependencies) {
            if (depId.empty() || depId == extensionId) {
                continue;
            }
            if (!HasExtension(depId)) {
                NOVA_LOG(("ExtensionRegistry: missing extensionDependency '" + depId + "' required by content pack in '" + extensionId + "'").c_str(), LogType::Error);
                ent->state = Entry::Failed;
                loadingStack.erase(extensionId);
                return false;
            }
            if (!loadById(depId)) {
                NOVA_LOG(("ExtensionRegistry: failed to load extensionDependency '" + depId + "' required by content pack in '" + extensionId + "'").c_str(), LogType::Error);
                ent->state = Entry::Failed;
                loadingStack.erase(extensionId);
                return false;
            }
        }

        const auto trustedLibrary = TrustedFile(ent->libFullPath, ent->libraryRoot, serviceMode_);
        if (trustedLibrary != fs::path(ent->libFullPath)) {
            NOVA_LOG(("ExtensionRegistry: library path is no longer trusted for '" + extensionId + "'").c_str(), LogType::Error);
            ent->state = Entry::Failed;
            loadingStack.erase(extensionId);
            return false;
        }

        auto lm = loader_.LoadModule(ent->libFullPath);
        if (!lm) {
            ent->state = Entry::Failed;
            loadingStack.erase(extensionId);
            return false;
        }

        ent->loadedModule = lm;
        ent->state = Entry::Loaded;
        loadedOrder_.push_back(extensionId);

        if (ent->loadedModule->instance) {
            try {
                ent->loadedModule->instance->StartupModule();
            } catch (const std::exception& e) {
                NOVA_LOG(("ExtensionRegistry: startup failed for '" + extensionId + "': " + std::string(e.what())).c_str(), LogType::Error);
                loader_.UnloadModule(ent->loadedModule);
                ent->loadedModule = nullptr;
                ent->state = Entry::Failed;
                loadingStack.erase(extensionId);
                return false;
            } catch (...) {
                NOVA_LOG(("ExtensionRegistry: startup failed for '" + extensionId + "' due to unknown exception").c_str(), LogType::Error);
                loader_.UnloadModule(ent->loadedModule);
                ent->loadedModule = nullptr;
                ent->state = Entry::Failed;
                loadingStack.erase(extensionId);
                return false;
            }
        }

        loadingStack.erase(extensionId);
        return true;
    };

    return loadById(id);
}

bool ExtensionRegistry::UnloadExtensionById(const std::string& id) {
    auto ent = FindEntry(id);
    if (!ent) return false;
    for (const auto& candidate : entries_) {
        if (!candidate || candidate->state != Entry::Loaded) continue;
        if (candidate->desc.id == id) continue;
        for (const auto& dependencyId : candidate->desc.dependencies) {
            if (dependencyId == id) {
                NOVA_LOG(("ExtensionRegistry: cannot unload '" + id + "' while dependent extension '" + candidate->desc.id + "' is loaded").c_str(), LogType::Warning);
                return false;
            }
        }
        for (const auto& depId : candidate->desc.extensionDependencies) {
            if (depId == id) {
                NOVA_LOG(("ExtensionRegistry: cannot unload '" + id + "' while content-pack dependency in extension '" + candidate->desc.id + "' is active").c_str(), LogType::Warning);
                return false;
            }
        }
    }
    if (ent->state != Entry::Loaded) return true;
    if (ent->loadedModule && ent->loadedModule->instance) {
        try { ent->loadedModule->instance->ShutdownModule(); } catch (...) {}
    }
    if (ent->loadedModule) {
        loader_.UnloadModule(ent->loadedModule);
        ent->loadedModule = nullptr;
    }
    ent->state = Entry::Unloaded;

    auto it = std::find(loadedOrder_.begin(), loadedOrder_.end(), id);
    if (it != loadedOrder_.end()) {
        loadedOrder_.erase(it);
    }

    return true;
}

void ExtensionRegistry::UnloadAllExtensions() {
    // Unload in reverse order of loading to respect dependencies
    std::vector<std::string> toUnload = loadedOrder_;
    std::reverse(toUnload.begin(), toUnload.end());

    for (const auto& id : toUnload) {
        UnloadExtensionById(id);
    }

    // Fallback for any extensions that might have been loaded outside the normal path
    for (auto& e : entries_) {
        if (e && e->state == Entry::Loaded) {
            UnloadExtensionById(e->desc.id);
        }
    }
}

void ExtensionRegistry::ApplyCliArguments(int argc, const char* argv[]) {
    NOVA_LOG("Dispatching CLI arguments to extensions...", LogType::Log);

    for (const auto& e : entries_) {
        if (!e || e->state != Entry::Loaded || !e->loadedModule || !e->loadedModule->instance) {
            continue;
        }

        auto* cliProvider = dynamic_cast<IExtensionCliProvider*>(e->loadedModule->instance);
        if (cliProvider) {
            auto descriptors = cliProvider->GetCliArgDescriptors();
            if (descriptors.empty()) {
                continue;
            }

            auto matchedArgs = Utils::CommandLineParsing::ParseExtensionArguments(argc, argv, descriptors);
            if (!matchedArgs.empty()) {
                NOVA_LOG(("Applying " + std::to_string(matchedArgs.size()) + " CLI arguments to extension: " + e->desc.id).c_str(), LogType::Log);
                cliProvider->ApplyCliArgs(matchedArgs);
            }
        }
    }
}

ExtensionRegistry::~ExtensionRegistry() {
    UnloadAllExtensions();
}
