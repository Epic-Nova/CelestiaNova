#include "CanvasCore.h"
#include "Utils/CanvasTerminal.h"

#include <algorithm>
#include <cctype>
#include <chrono>
#include <ctime>
#include <exception>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <limits>
#include <iterator>
#include <mutex>
#include <optional>
#include <sstream>
#include <string_view>
#include <set>

#include "Core/ExtensionDescriptorJson.h"
#include "Core/NovaLog.h"
#include "Core/ExtensionRegistry.h"
#include "Core/RequirementResolver.h"
#include "Core/StatusApiSurface.h"
#include "Core/ProgressTracker.h"
#include "ExtensionSpecific/IInstanceConnectivityProvider.h"
#include "ExtensionSpecific/INovaCapabilityProvider.h"
#include "ExtensionSpecific/IOrchestrationSurfaces.h"
#include "ExtensionSpecific/ISignalCoreSurfaces.h"
#include "ExtensionSpecific/IMenuActionProvider.h"
#include "ExtensionSpecific/ICanvasLiveFieldProvider.h"
#include "ExtensionSpecific/ICanvasMenuBodyProvider.h"
#include "MenuSchema/CanvasMenuRuntime.h"
#include "Utils/CommandLineOptions.h"

#include "json.hpp"

#if defined(CanvasCore_EXPORTS)
#define CANVASCORE_CABI_EXPORT NOVA_EXPORT
#else
#define CANVASCORE_CABI_EXPORT
#endif

namespace {

using CanvasCoreResolveRequest = Core::RequirementResolver::CoreRequirementResolveRequest;
using CanvasCoreResolveResult = Core::RequirementResolver::CoreRequirementResolveResult;
using CanvasCoreResolveOption = Core::RequirementResolver::CoreRequirementResolvedOption;

constexpr std::size_t kMaxCanvasToastQueueSize = 64;
constexpr std::size_t kMaxPersistentInfosPerMenu = 64;
constexpr char kGlobalCanvasMenuId[] = "__global__";

enum class EProviderScope {
    Any,
    Orchestrator,
    Service,
};

struct FDescriptorSnapshot {
    Core::ExtensionDescriptor Descriptor;
    std::string DescriptorPath;
    nlohmann::json DescriptorJson;
};

std::string NowUtcIso8601() {
    const auto now = std::chrono::system_clock::now();
    const std::time_t timestamp = std::chrono::system_clock::to_time_t(now);

    std::tm utc{};
#if defined(_WIN32)
    gmtime_s(&utc, &timestamp);
#else
    if (!gmtime_r(&timestamp, &utc)) return {};
#endif

    std::ostringstream stream;
    stream << std::put_time(&utc, "%Y-%m-%dT%H:%M:%SZ");
    return stream.str();
}

Core::CanvasNotificationSeverity ToCanvasSeverity(const Core::SignalNotificationSeverity severity) {
    switch (severity) {
        case Core::SignalNotificationSeverity::Success:
            return Core::CanvasNotificationSeverity::Success;
        case Core::SignalNotificationSeverity::Warning:
            return Core::CanvasNotificationSeverity::Warning;
        case Core::SignalNotificationSeverity::Error:
            return Core::CanvasNotificationSeverity::Error;
        case Core::SignalNotificationSeverity::Critical:
            return Core::CanvasNotificationSeverity::Critical;
        case Core::SignalNotificationSeverity::Info:
        default:
            return Core::CanvasNotificationSeverity::Info;
    }
}

std::string ToCanvasModeLabel(const Core::NovaInstanceConnectivityRole role) {
    switch (role) {
        case Core::NovaInstanceConnectivityRole::Host:
            return "HOST";
        case Core::NovaInstanceConnectivityRole::Client:
            return "CLIENT";
        case Core::NovaInstanceConnectivityRole::Standalone:
            return "LOCAL";
        case Core::NovaInstanceConnectivityRole::Unknown:
        default:
            return "UNKNOWN";
    }
}

std::string NormalizeMenuId(const std::string& menuId) {
    return menuId.empty() ? std::string(kGlobalCanvasMenuId) : menuId;
}

std::string BuildPersistentInfoDedupKey(const std::string& menuId,
                                        const std::string& fieldId,
                                        const std::string& code,
                                        const std::string& message,
                                        const std::string& source) {
    return NormalizeMenuId(menuId) + "|" + fieldId + "|" + code + "|" + message + "|" + source;
}

int Priority(const Core::CanvasToastNotification& toast) {
    // Severity takes precedence, then an explicit acknowledgement breaks ties.
    return 2 * static_cast<int>(toast.Severity) + static_cast<int>(toast.bRequireAcknowledge);
}

bool MenuIdMatches(const std::string& targetMenuId, const std::string& activeMenuId) {
    const std::string normalizedTarget = NormalizeMenuId(targetMenuId);
    const std::string normalizedActive = NormalizeMenuId(activeMenuId);

    if (normalizedTarget == kGlobalCanvasMenuId || normalizedActive == kGlobalCanvasMenuId) {
        return true;
    }

    if (normalizedTarget == normalizedActive) {
        return true;
    }

    const std::string scopedTarget = "::" + normalizedTarget;
    if (normalizedActive.size() > scopedTarget.size() &&
        normalizedActive.compare(normalizedActive.size() - scopedTarget.size(), scopedTarget.size(), scopedTarget) == 0) {
        return true;
    }

    const std::string scopedActive = "::" + normalizedActive;
    if (normalizedTarget.size() > scopedActive.size() &&
        normalizedTarget.compare(normalizedTarget.size() - scopedActive.size(), scopedActive.size(), scopedActive) == 0) {
        return true;
    }

    return false;
}

double ParseDoubleOrDefault(const std::string& value, const double fallback) {
    if (value.empty()) {
        return fallback;
    }

    try {
        return std::stod(value);
    } catch (...) {
        return fallback;
    }
}

float Clamp01(const double value) {
    if (value < 0.0) {
        return 0.0f;
    }
    if (value > 1.0) {
        return 1.0f;
    }
    return static_cast<float>(value);
}

bool GetJsonPathValue(const nlohmann::json& root, const std::string& path, nlohmann::json& outValue) {
    if (path.empty()) return false;
    
    std::vector<std::string> segments;
    std::string current;
    for (char ch : path) {
        if (ch == '.') {
            if (!current.empty()) segments.push_back(current);
            current.clear();
            continue;
        }
        current.push_back(ch);
    }
    if (!current.empty()) segments.push_back(current);

    const nlohmann::json* node = &root;
    for (const auto& segment : segments) {
        if (!node->is_object() || !node->contains(segment)) return false;
        node = &((*node)[segment]);
    }
    outValue = *node;
    return true;
}

bool SetJsonPathValue(nlohmann::json& root, const std::string& path, const nlohmann::json& value) {
    if (path.empty()) return false;
    
    std::vector<std::string> segments;
    std::string current;
    for (char ch : path) {
        if (ch == '.') {
            if (!current.empty()) segments.push_back(current);
            current.clear();
            continue;
        }
        current.push_back(ch);
    }
    if (!current.empty()) segments.push_back(current);

    if (segments.empty()) return false;

    nlohmann::json* node = &root;
    for (std::size_t idx = 0; idx < segments.size(); ++idx) {
        const std::string& segment = segments[idx];
        const bool isLeaf = idx + 1 == segments.size();
        if (isLeaf) {
            (*node)[segment] = value;
            return true;
        }
        nlohmann::json& next = (*node)[segment];
        if (!next.is_object()) next = nlohmann::json::object();
        node = &next;
    }
    return false;
}

nlohmann::json LoadGlobalConfig() {
    try {
        namespace fs = std::filesystem;
        const fs::path configPath = fs::current_path() / "Configs" / "app_config.json";
        if (fs::exists(configPath)) {
            std::ifstream configFile(configPath);
            nlohmann::json configJson;
            configFile >> configJson;
            return configJson;
        }
    } catch (...) {}
    return nlohmann::json::object();
}

void SaveGlobalConfig(const nlohmann::json& config) {
    try {
        namespace fs = std::filesystem;
        const fs::path configDir = fs::current_path() / "Configs";
        if (!fs::exists(configDir)) {
            fs::create_directories(configDir);
        }
        const fs::path configPath = configDir / "app_config.json";
        std::ofstream configFile(configPath);
        configFile << config.dump(4);
    } catch (...) {}
}

std::string ToLower(std::string value) {
    std::transform(value.begin(), value.end(), value.begin(), [](unsigned char ch) {
        return static_cast<char>(std::tolower(ch));
    });
    return value;
}

std::string NormalizePath(std::string value) {
    std::replace(value.begin(), value.end(), '\\', '/');
    return ToLower(std::move(value));
}

bool IsOrchestratorDescriptorPath(const std::string& descriptorPath) {
    const std::string normalized = NormalizePath(descriptorPath);
    return normalized.find("/extensions/orchestrators/") != std::string::npos ||
           normalized.find("extensions/orchestrators/") != std::string::npos;
}

bool IsServiceDescriptorPath(const std::string& descriptorPath) {
    const std::string normalized = NormalizePath(descriptorPath);
    return normalized.find("/extensions/services/") != std::string::npos ||
           normalized.find("extensions/services/") != std::string::npos;
}

const nlohmann::json* TryReadPath(const nlohmann::json& object,
                                  const std::vector<std::string>& pathSegments) {
    const nlohmann::json* current = &object;
    for (const auto& segment : pathSegments) {
        if (!current->is_object()) {
            return nullptr;
        }

        const auto it = current->find(segment);
        if (it == current->end()) {
            return nullptr;
        }

        current = &(*it);
    }

    return current;
}

std::vector<std::string> ReadStringArrayAtPath(const nlohmann::json& object,
                                               const std::vector<std::string>& pathSegments) {
    std::vector<std::string> values;
    const auto* node = TryReadPath(object, pathSegments);
    if (!node || !node->is_array()) {
        return values;
    }

    for (const auto& entry : *node) {
        if (!entry.is_string()) {
            continue;
        }
        const std::string value = entry.get<std::string>();
        if (!value.empty()) {
            values.push_back(value);
        }
    }

    return values;
}

std::string ReadContextValue(const CanvasCoreResolveRequest& request, const std::string& key) {
    for (const auto& entry : request.ContextValues) {
        if (entry.first == key) {
            return entry.second;
        }
    }

    return "";
}

bool IsExcludedProvider(const std::string& extensionId, EProviderScope scope) {
    if (scope == EProviderScope::Orchestrator) {
        return extensionId == "coreorchestrator";
    }
    if (scope == EProviderScope::Service) {
        return extensionId == "coreservice";
    }

    return false;
}

bool MatchesScope(const FDescriptorSnapshot& descriptor, EProviderScope scope) {
    if (scope == EProviderScope::Any) {
        return true;
    }

    if (scope == EProviderScope::Orchestrator) {
        return IsOrchestratorDescriptorPath(descriptor.DescriptorPath);
    }

    if (scope == EProviderScope::Service) {
        return IsServiceDescriptorPath(descriptor.DescriptorPath);
    }

    return false;
}

std::vector<FDescriptorSnapshot> CollectDescriptorSnapshots() {
    auto& registry = Core::ExtensionRegistry::Instance();
    registry.Discover("Extensions");

    std::vector<FDescriptorSnapshot> snapshots;
    for (const auto& descriptor : registry.ListExtensionDescriptors()) {
        FDescriptorSnapshot snapshot;
        snapshot.Descriptor = descriptor;
        snapshot.DescriptorPath = registry.GetExtensionDescriptorPath(descriptor.id);
        snapshot.DescriptorJson = Core::ExtensionDescriptorJson::LoadDescriptorJsonById(descriptor.id);
        snapshots.push_back(std::move(snapshot));
    }

    std::sort(snapshots.begin(), snapshots.end(), [](const FDescriptorSnapshot& left, const FDescriptorSnapshot& right) {
        const std::string leftName = left.Descriptor.name.empty() ? left.Descriptor.id : left.Descriptor.name;
        const std::string rightName = right.Descriptor.name.empty() ? right.Descriptor.id : right.Descriptor.name;
        if (leftName == rightName) {
            return left.Descriptor.id < right.Descriptor.id;
        }

        return leftName < rightName;
    });

    return snapshots;
}

std::string ResolveDisplayName(const FDescriptorSnapshot& descriptor) {
    if (descriptor.DescriptorJson.is_object()) {
        const auto nameIt = descriptor.DescriptorJson.find("name");
        if (nameIt != descriptor.DescriptorJson.end() && nameIt->is_string()) {
            const std::string value = nameIt->get<std::string>();
            if (!value.empty()) {
                return value;
            }
        }
    }

    if (!descriptor.Descriptor.name.empty()) {
        return descriptor.Descriptor.name;
    }

    return descriptor.Descriptor.id;
}

std::string ExtractDescriptorFolderTag(const FDescriptorSnapshot& descriptor) {
    std::string path = descriptor.DescriptorPath;
    if (path.empty()) {
        return "";
    }

    std::replace(path.begin(), path.end(), '\\', '/');
    std::string tag;

    std::size_t pos = path.find("/Extensions/");
    if (pos == std::string::npos) {
        pos = path.find("/extensions/");
    }

    if (pos != std::string::npos) {
        tag = path.substr(pos + std::string("/Extensions/").size());
    } else {
        tag = path;
    }

    std::size_t lastSlash = tag.find_last_of('/');
    if (lastSlash != std::string::npos) {
        tag = tag.substr(0, lastSlash);
    }

    return tag;
}

void AddUniqueOption(std::vector<CanvasCoreResolveOption>& outOptions,
                     std::set<std::string>& seenValues,
                     const std::string& label,
                     const std::string& value,
                     const std::string& description) {
    if (value.empty()) {
        return;
    }

    if (!seenValues.insert(value).second) {
        return;
    }

    CanvasCoreResolveOption option;
    option.Label = label.empty() ? value : label;
    option.Value = value;
    option.Description = description;
    outOptions.push_back(std::move(option));
}

std::vector<CanvasCoreResolveOption> BuildInstalledProviderOptions(EProviderScope scope) {
    struct FProviderRow {
        std::string FolderTag;
        std::string DisplayName;
        std::string Id;
        std::string Description;
    };

    std::vector<FProviderRow> rows;
    for (const auto& descriptor : CollectDescriptorSnapshots()) {
        if (!MatchesScope(descriptor, scope)) {
            continue;
        }
        if (IsExcludedProvider(descriptor.Descriptor.id, scope)) {
            continue;
        }

        FProviderRow row;
        row.FolderTag = ExtractDescriptorFolderTag(descriptor);
        row.DisplayName = ResolveDisplayName(descriptor);
        row.Id = descriptor.Descriptor.id;
        row.Description = descriptor.Descriptor.description;
        rows.push_back(std::move(row));
    }

    std::sort(rows.begin(), rows.end(), [](const FProviderRow& left, const FProviderRow& right) {
        if (left.FolderTag == right.FolderTag) {
            if (left.DisplayName == right.DisplayName) {
                return left.Id < right.Id;
            }
            return left.DisplayName < right.DisplayName;
        }
        return left.FolderTag < right.FolderTag;
    });

    std::vector<CanvasCoreResolveOption> options;
    std::set<std::string> seen;
    for (const auto& row : rows) {
        std::string label = row.DisplayName;
        if (!row.FolderTag.empty()) {
            label = "[" + row.FolderTag + "] " + row.DisplayName;
        }
        AddUniqueOption(options, seen, label, row.Id, row.Description);
    }

    return options;
}

std::vector<std::string> CollectProviderContentPacks(const FDescriptorSnapshot& descriptor) {
    std::set<std::string> packs;

    const auto optionalPacks = ReadStringArrayAtPath(descriptor.DescriptorJson, {"optional", "contentPacks"});
    for (const auto& pack : optionalPacks) {
        packs.insert(pack);
    }

    auto* instance = Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance(descriptor.Descriptor.id);
    if (instance) {
        auto* capabilityProvider = dynamic_cast<Core::INovaCapabilityProvider*>(instance);
        if (capabilityProvider) {
            try {
                const auto capability = capabilityProvider->GetCapabilityDescriptor();
                for (const auto& pack : capability.contentPacks) {
                    if (!pack.empty()) {
                        packs.insert(pack);
                    }
                }
            } catch (...) {
            }
        }
    }

    return std::vector<std::string>(packs.begin(), packs.end());
}

std::vector<std::string> CollectProviderServiceCapabilities(const FDescriptorSnapshot& descriptor) {
    std::set<std::string> capabilities;

    const auto optionalCapabilities = ReadStringArrayAtPath(descriptor.DescriptorJson, {"optional", "serviceCapabilities"});
    for (const auto& capability : optionalCapabilities) {
        capabilities.insert(capability);
    }

    auto* instance = Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance(descriptor.Descriptor.id);
    if (instance) {
        auto* capabilityProvider = dynamic_cast<Core::INovaCapabilityProvider*>(instance);
        if (capabilityProvider) {
            try {
                const auto capability = capabilityProvider->GetCapabilityDescriptor();
                for (const auto& capabilityId : capability.serviceCapabilities) {
                    if (!capabilityId.empty()) {
                        capabilities.insert(capabilityId);
                    }
                }
            } catch (...) {
            }
        }
    }

    return std::vector<std::string>(capabilities.begin(), capabilities.end());
}

std::vector<CanvasCoreResolveOption> BuildContentPackOptions(const std::string& providerId) {
    std::vector<CanvasCoreResolveOption> options;
    std::set<std::string> seen;
    if (providerId.empty()) {
        return options;
    }

    const auto snapshots = CollectDescriptorSnapshots();
    auto match = std::find_if(snapshots.begin(), snapshots.end(), [&providerId](const FDescriptorSnapshot& descriptor) {
        return descriptor.Descriptor.id == providerId;
    });

    if (match == snapshots.end()) {
        return options;
    }

    for (const auto& pack : CollectProviderContentPacks(*match)) {
        AddUniqueOption(options, seen, pack, pack, "Installed content pack");
    }

    return options;
}

std::vector<CanvasCoreResolveOption> BuildOrchestratorInteractionOptions(const std::string& providerId,
                                                                         const std::string& contentPackId) {
    std::vector<CanvasCoreResolveOption> options;
    std::set<std::string> seen;

    if (providerId.empty()) {
        return options;
    }

    auto addFromLifecycleProvider = [&](const std::string& sourceProviderId, const std::string& sourceTag) {
        auto* instance = Core::ExtensionRegistry::Instance().GetLoadedExtensionInstance(sourceProviderId);
        if (!instance) {
            return;
        }

        auto* interactionProvider = dynamic_cast<Core::IOrchestratorInteractionLifecycleProvider*>(instance);
        if (!interactionProvider) {
            return;
        }

        try {
            const auto contract = interactionProvider->GetInteractionLifecycleContract();
            for (const auto& action : contract.actions) {
                const std::string actionId = action.actionId;
                const std::string label = action.displayName.empty() ? actionId : action.displayName;
                std::string description = action.description;
                if (!contentPackId.empty()) {
                    description = "Pack '" + contentPackId + "': " + description;
                }
                if (!sourceTag.empty()) {
                    if (!description.empty()) {
                        description += " ";
                    }
                    description += "(" + sourceTag + ")";
                }
                AddUniqueOption(options, seen, label, actionId, description);
            }
        } catch (...) {
        }
    };

    addFromLifecycleProvider(providerId, "provider");
    if (options.empty() && providerId != "coreorchestrator") {
        addFromLifecycleProvider("coreorchestrator", "coreorchestrator fallback");
    }

    return options;
}

std::vector<CanvasCoreResolveOption> BuildServiceInteractionOptions(const std::string& providerId,
                                                                    const std::string& contentPackId) {
    std::vector<CanvasCoreResolveOption> options;
    std::set<std::string> seen;

    if (providerId.empty()) {
        return options;
    }

    const auto snapshots = CollectDescriptorSnapshots();
    auto match = std::find_if(snapshots.begin(), snapshots.end(), [&providerId](const FDescriptorSnapshot& descriptor) {
        return descriptor.Descriptor.id == providerId;
    });

    auto addFromSnapshotCapabilities = [&](const FDescriptorSnapshot& descriptor, const std::string& sourceTag) {
        for (const auto& capabilityId : CollectProviderServiceCapabilities(descriptor)) {
            std::string description = "Service interaction capability";
            if (!contentPackId.empty()) {
                description = "Pack '" + contentPackId + "': " + description;
            }
            if (!sourceTag.empty()) {
                description += " (" + sourceTag + ")";
            }
            AddUniqueOption(options, seen, capabilityId, capabilityId, description);
        }
    };

    if (match != snapshots.end()) {
        addFromSnapshotCapabilities(*match, "provider");
    }

    if (options.empty()) {
        auto coreService = std::find_if(snapshots.begin(), snapshots.end(), [](const FDescriptorSnapshot& descriptor) {
            return descriptor.Descriptor.id == "coreservice";
        });
        if (coreService != snapshots.end()) {
            addFromSnapshotCapabilities(*coreService, "coreservice fallback");
        }
    }

    return options;
}

std::vector<CanvasCoreResolveOption> BuildHelpCatalogEndpointOptions() {
    std::vector<CanvasCoreResolveOption> options;
    std::set<std::string> seen;

    AddUniqueOption(options,
                    seen,
                    "Installed Extensions Status",
                    "/api/v1/status/extensions",
                    "Aggregated extension inventory and health surface");

    for (const auto& endpoint : Core::StatusApiSurface::ListDeclaredHealthEndpoints()) {
        AddUniqueOption(options, seen, endpoint, endpoint, "Declared health endpoint");
    }

    for (const auto& endpoint : Core::StatusApiSurface::ListDeclaredContentEndpoints()) {
        AddUniqueOption(options, seen, endpoint, endpoint, "Declared content endpoint");
    }

    return options;
}

std::vector<CanvasCoreResolveOption> BuildHelpTopicOptions(const std::string& providerId) {
    std::vector<CanvasCoreResolveOption> options;
    std::set<std::string> seen;

    if (providerId.empty()) {
        return options;
    }

    const auto snapshots = CollectDescriptorSnapshots();
    auto match = std::find_if(snapshots.begin(), snapshots.end(), [&providerId](const FDescriptorSnapshot& descriptor) {
        return descriptor.Descriptor.id == providerId;
    });

    if (match == snapshots.end()) {
        return options;
    }

    for (const auto& capability : CollectProviderServiceCapabilities(*match)) {
        AddUniqueOption(options,
                        seen,
                        "Capability: " + capability,
                        "capability:" + capability,
                        "Extension-provided interaction capability");
    }

    for (const auto& pack : CollectProviderContentPacks(*match)) {
        AddUniqueOption(options,
                        seen,
                        "Content Pack: " + pack,
                        "contentpack:" + pack,
                        "Extension-provided content pack");
    }

    for (const auto& endpoint : ReadStringArrayAtPath(match->DescriptorJson, {"optional", "healthEndpoints"})) {
        AddUniqueOption(options,
                        seen,
                        "Health Endpoint: " + endpoint,
                        "health:" + endpoint,
                        "Provider health integration endpoint");
    }

    for (const auto& endpoint : ReadStringArrayAtPath(match->DescriptorJson, {"optional", "contentEndpoints"})) {
        AddUniqueOption(options,
                        seen,
                        "Content Endpoint: " + endpoint,
                        "content:" + endpoint,
                        "Provider content integration endpoint");
    }

    return options;
}

const Core::ISignalNotificationBus* ResolveSignalNotificationBus() {
    auto& registry = Core::ExtensionRegistry::Instance();
    const auto descriptors = registry.ListExtensionDescriptors();

    const Core::ISignalNotificationBus* selected = nullptr;
    int selectedPriority = std::numeric_limits<int>::lowest();

    for (const auto& descriptor : descriptors) {
        auto* instance = registry.GetLoadedExtensionInstance(descriptor.id);
        if (!instance) {
            continue;
        }

        auto* bus = dynamic_cast<Core::ISignalNotificationBus*>(instance);
        if (!bus) {
            continue;
        }

        const int priority = bus->GetSignalNotificationBusPriority();
        if (!selected || priority > selectedPriority) {
            selected = bus;
            selectedPriority = priority;
        }
    }

    return selected;
}

const Core::IInstanceConnectivityProvider* ResolveConnectivityProvider(std::string& outProviderId) {
    outProviderId.clear();

    auto& registry = Core::ExtensionRegistry::Instance();
    const auto descriptors = registry.ListExtensionDescriptors();

    const Core::IInstanceConnectivityProvider* selected = nullptr;
    int selectedPriority = std::numeric_limits<int>::lowest();

    for (const auto& descriptor : descriptors) {
        auto* instance = registry.GetLoadedExtensionInstance(descriptor.id);
        if (!instance) {
            continue;
        }

        auto* provider = dynamic_cast<Core::IInstanceConnectivityProvider*>(instance);
        if (!provider) {
            continue;
        }

        const int priority = provider->GetInstanceConnectivityPriority();
        if (!selected || priority > selectedPriority) {
            selected = provider;
            selectedPriority = priority;
            outProviderId = descriptor.id;
        }
    }

    return selected;
}

CanvasCoreResolveResult ResolveRequirementForCanvasCore(const CanvasCoreResolveRequest& request) {
    CanvasCoreResolveResult result;
    std::vector<CanvasCoreResolveOption> options;

    const std::string providerId = ReadContextValue(request, "providerId");
    const std::string contentPackId = ReadContextValue(request, "contentPackId");

    if (request.RequirementKey == "catalog.extensions") {
        options = BuildInstalledProviderOptions(EProviderScope::Any);
    } else if (request.RequirementKey == "catalog.orchestrators") {
        options = BuildInstalledProviderOptions(EProviderScope::Orchestrator);
    } else if (request.RequirementKey == "catalog.services") {
        options = BuildInstalledProviderOptions(EProviderScope::Service);
    } else if (request.RequirementKey == "catalog.contentpacks.byProvider") {
        options = BuildContentPackOptions(providerId);
    } else if (request.RequirementKey == "catalog.interactions.byProvider") {
        const auto snapshots = CollectDescriptorSnapshots();
        auto match = std::find_if(snapshots.begin(), snapshots.end(), [&providerId](const FDescriptorSnapshot& descriptor) {
            return descriptor.Descriptor.id == providerId;
        });

        if (match != snapshots.end() && IsOrchestratorDescriptorPath(match->DescriptorPath)) {
            options = BuildOrchestratorInteractionOptions(providerId, contentPackId);
        } else {
            options = BuildServiceInteractionOptions(providerId, contentPackId);
        }
    } else if (request.RequirementKey == "catalog.interactions.byContentPack") {
        const auto snapshots = CollectDescriptorSnapshots();
        auto match = std::find_if(snapshots.begin(), snapshots.end(), [&providerId](const FDescriptorSnapshot& descriptor) {
            return descriptor.Descriptor.id == providerId;
        });

        if (match != snapshots.end() && IsOrchestratorDescriptorPath(match->DescriptorPath)) {
            options = BuildOrchestratorInteractionOptions(providerId, contentPackId);
        } else {
            options = BuildServiceInteractionOptions(providerId, contentPackId);
        }
    } else if (request.RequirementKey == "help.catalog.endpoints") {
        options = BuildHelpCatalogEndpointOptions();
    } else if (request.RequirementKey == "help.topics.byProvider") {
        options = BuildHelpTopicOptions(providerId);
    } else {
        result.Success = false;
        result.ErrorCode = "UnsupportedRequirement";
        result.ErrorMessage = "CanvasCore resolver does not support requirement key '" + request.RequirementKey + "'.";
        return result;
    }

    if (options.empty()) {
        result.Success = false;
        result.ErrorCode = "NoOptions";
        result.ErrorMessage = "No options were available for requirement key '" + request.RequirementKey + "'.";
        return result;
    }

    result.Success = true;
    result.Options = std::move(options);
    return result;
}

extern "C" CANVASCORE_CABI_EXPORT bool CanvasCore_ResolveRequirement(const void* requestPtr, void* resultPtr) {
    return Core::RequirementResolver::DispatchResolveRequest(requestPtr, resultPtr, ResolveRequirementForCanvasCore);
}

} // namespace

CanvasCoreModule::CanvasCoreModule() : Runtime_(std::make_unique<CanvasCore::CanvasMenuRuntime>()) {}
CanvasCoreModule::~CanvasCoreModule() {}

void CanvasCoreModule::StartupModule() {
    NOVA_LOG("[CanvasCore] StartupModule starting...", LogType::Log);
    
    // We defer ReloadMenuDefinitions until first use (lazy load) or main loop start.
    // This breaks the recursive initialization cycle where CanvasCore would try
    // to resolve menu meta from other extensions while the registry was still
    // loading them.
    
    std::string startupMessage = "[CanvasCore] StartupModule called. Ready.";
    NOVA_LOG(startupMessage.c_str(), LogType::Log);

    Core::CanvasToastNotification startupToast;
    startupToast.SourceExtensionId = "canvascore";
    startupToast.Title = "CanvasCore active";
    startupToast.Message = "Canvas status and notification surfaces are available.";
    startupToast.Severity = Core::CanvasNotificationSeverity::Info;
    startupToast.DisplayDurationMs = 3000;
    QueueToast(std::move(startupToast));

}

void CanvasCoreModule::ShutdownModule() {
    {
        std::lock_guard<std::mutex> lock(UiStateMutex_);
        ToastQueue_.clear();
        PersistentInfosByMenu_.clear();
        PersistentInfoKeys_.clear();
        LastObservedSignalSequence_ = 0;
        RuntimeNotificationCounter_ = 0;
    }

    Runtime_.reset();
    NOVA_LOG("[CanvasCore] ShutdownModule called", LogType::Log);
}

bool CanvasCoreModule::ReloadMenuDefinitions(std::vector<Core::FJsonParseIssue>& outIssues) {
    if (!Runtime_) {
        Runtime_ = std::make_unique<CanvasCore::CanvasMenuRuntime>();
    }

    ClearPersistentInfosForMenu(kGlobalCanvasMenuId);

    const bool loaded = Runtime_->ReloadMenuDefinitions(outIssues);
    HasReloadedOnFirstUse_ = true;

    int errorCount = 0;
    int warningCount = 0;
    for (const auto& issue : outIssues) {
        if (issue.Severity != Core::EJsonParseSeverity::Error &&
            issue.Severity != Core::EJsonParseSeverity::Warning) {
            continue;
        }

        const std::string issueCode =
            issue.Severity == Core::EJsonParseSeverity::Error
                ? "MenuDefinitionError"
                : "MenuDefinitionWarning";

        RecordPersistentInfo(
            kGlobalCanvasMenuId,
            "",
            issueCode,
            issue.JsonPath + " - " + issue.Message,
            "canvas.menuDefinitions");

        if (issue.Severity == Core::EJsonParseSeverity::Error) {
            ++errorCount;
        } else {
            ++warningCount;
        }
    }

    if (errorCount > 0 || warningCount > 0) {
        Core::CanvasToastNotification toast;
        toast.SourceExtensionId = "canvascore";
        toast.Title = "Canvas menu diagnostics";
        toast.Message = std::to_string(errorCount) + " error(s), " +
                        std::to_string(warningCount) + " warning(s) while loading menu definitions.";
        toast.Severity = errorCount > 0 ? Core::CanvasNotificationSeverity::Error
                                        : Core::CanvasNotificationSeverity::Warning;
        toast.DisplayDurationMs = 6500;
        QueueToast(std::move(toast));
    }

    return loaded;
}

std::vector<std::string> CanvasCoreModule::ListMenuIds() const {
    if (!HasReloadedOnFirstUse_) {
        std::vector<Core::FJsonParseIssue> issues;
        const_cast<CanvasCoreModule*>(this)->ReloadMenuDefinitions(issues);
        HasReloadedOnFirstUse_ = true;
    }
    return Runtime_ ? Runtime_->ListMenuIds() : std::vector<std::string>{};
}

bool CanvasCoreModule::GetMenuDefinition(const std::string& menuId,
                                         CanvasCore::MenuSchema::FCanvasMenuDefinition& outMenu) const {
    if (!HasReloadedOnFirstUse_) {
        std::vector<Core::FJsonParseIssue> issues;
        const_cast<CanvasCoreModule*>(this)->ReloadMenuDefinitions(issues);
        HasReloadedOnFirstUse_ = true;
    }
    return Runtime_ ? Runtime_->GetMenuDefinition(menuId, outMenu) : false;
};

CanvasCore::MenuSchema::FCanvasRequirementResolveResult CanvasCoreModule::ResolveFieldRequirement(
    const std::string& menuId,
    const std::string& fieldId,
    const std::string& consumerExtensionId,
    const std::vector<CanvasCore::FCanvasFieldValue>& contextValues) const {
    PumpSignalNotifications();

    if (!Runtime_) {
        CanvasCore::MenuSchema::FCanvasRequirementResolveResult result;
        result.Success = false;
        result.ErrorCode = "RuntimeUnavailable";
        result.ErrorMessage = "CanvasCore runtime is not initialized.";
        RecordPersistentInfo(menuId, fieldId, result.ErrorCode, result.ErrorMessage, "canvas.requirementResolver");

        Core::CanvasToastNotification toast;
        toast.SourceExtensionId = "canvascore";
        toast.TargetMenuId = NormalizeMenuId(menuId);
        toast.TargetFieldId = fieldId;
        toast.Title = "Canvas resolver offline";
        toast.Message = result.ErrorMessage;
        toast.Severity = Core::CanvasNotificationSeverity::Error;
        QueueToast(std::move(toast));
        return result;
    }

    auto result = Runtime_->ResolveFieldRequirement(menuId, fieldId, consumerExtensionId, contextValues);
    if (!result.Success) {
        const std::string code = result.ErrorCode.empty() ? "RequirementResolveFailed" : result.ErrorCode;
        RecordPersistentInfo(menuId, fieldId, code, result.ErrorMessage, "canvas.requirementResolver");

        Core::CanvasToastNotification toast;
        toast.SourceExtensionId = "canvascore";
        toast.TargetMenuId = NormalizeMenuId(menuId);
        toast.TargetFieldId = fieldId;
        toast.Title = "Canvas resolver issue";
        toast.Message = result.ErrorMessage;
        toast.Severity =
            (code == "ResolverNotFound" || code == "ResolverInvocationFailed")
                ? Core::CanvasNotificationSeverity::Error
                : Core::CanvasNotificationSeverity::Warning;
        toast.DisplayDurationMs = 5200;
        QueueToast(std::move(toast));
    } else {
        ClearPersistentInfosForField(menuId, fieldId);
    }

    return result;
}

bool CanvasCoreModule::BuildSubmitPayload(const std::string& menuId,
                                          const std::vector<CanvasCore::FCanvasFieldValue>& collectedValues,
                                          std::string& outPayloadJson,
                                          std::string& outError) const {
    PumpSignalNotifications();

    if (!Runtime_) {
        outError = "CanvasCore runtime is not initialized.";
        RecordPersistentInfo(menuId, "", "RuntimeUnavailable", outError, "canvas.payloadBuilder");

        Core::CanvasToastNotification toast;
        toast.SourceExtensionId = "canvascore";
        toast.TargetMenuId = NormalizeMenuId(menuId);
        toast.Title = "Canvas submit unavailable";
        toast.Message = outError;
        toast.Severity = Core::CanvasNotificationSeverity::Error;
        QueueToast(std::move(toast));
        return false;
    }

    const bool success = Runtime_->BuildSubmitPayload(menuId, collectedValues, outPayloadJson, outError);
    if (!success) {
        RecordPersistentInfo(menuId, "", "SubmitPayloadBuildFailed", outError, "canvas.payloadBuilder");

        Core::CanvasToastNotification toast;
        toast.SourceExtensionId = "canvascore";
        toast.TargetMenuId = NormalizeMenuId(menuId);
        toast.Title = "Canvas submit payload failed";
        toast.Message = outError;
        toast.Severity = Core::CanvasNotificationSeverity::Error;
        toast.DisplayDurationMs = 5600;
        QueueToast(std::move(toast));
    }

    return success;
}

bool CanvasCoreModule::BuildMenuRenderFrame(const std::string& menuId,
                                            const std::size_t maxToasts,
                                            CanvasCore::FCanvasMenuRenderFrame& outFrame,
                                            std::string& outError) const {
    PumpSignalNotifications();

    outError.clear();
    outFrame = CanvasCore::FCanvasMenuRenderFrame{};
    outFrame.RequestedMenuId = menuId;
    outFrame.GeneratedAtUtc = NowUtcIso8601();

    if (!Runtime_) {
        outError = "CanvasCore runtime is not initialized.";
        RecordPersistentInfo(menuId, "", "RuntimeUnavailable", outError, "canvas.renderFrame");
        return false;
    }

    if (!Runtime_->GetMenuDefinition(menuId, outFrame.Menu)) {
        outError = "Menu '" + menuId + "' was not found in the Canvas runtime.";
        RecordPersistentInfo(menuId, "", "MenuNotFound", outError, "canvas.renderFrame");
        return false;
    }

    outFrame.ResolvedMenuId = menuId;
    outFrame.Chrome.StatusPill = GetCanvasStatusPill();
    outFrame.Chrome.PersistentInfos = GetCanvasPersistentInfos(menuId);
    // Taking a snapshot must never acknowledge a message or drain another view.
    if (maxToasts > 0) {
        std::lock_guard<std::mutex> lock(UiStateMutex_);
        for (const auto& entry : ToastQueue_) {
            if (!MenuIdMatches(entry.notification.TargetMenuId, menuId)) continue;
            outFrame.Chrome.Toasts.push_back(entry.notification);
            if (outFrame.Chrome.Toasts.size() == maxToasts) break;
        }
    }
    return true;
}

namespace {
using Json = nlohmann::json;
using Field = CanvasCore::MenuSchema::FCanvasFieldDefinition;
using FieldType = CanvasCore::MenuSchema::ECanvasFieldType;
using Values = std::unordered_map<std::string, std::string>;

bool IsSecret(const Field& field) {
    return field.Type == FieldType::PasswordString ||
           field.ValueStorage == CanvasCore::MenuSchema::ECanvasValueStorage::SecretStore;
}

bool Persistent(const Field& field) {
    return !IsSecret(field) && !field.OutputKey.empty() &&
           field.ValueStorage == CanvasCore::MenuSchema::ECanvasValueStorage::ConfigJson;
}

std::string Scalar(const Json& value) { return value.is_string() ? value.get<std::string>() : value.dump(); }

std::vector<CanvasCore::FCanvasFieldValue> Context(const Values& input) {
    std::vector<CanvasCore::FCanvasFieldValue> context;
    context.reserve(input.size());
    for (const auto& entry : input)
        context.push_back({entry.first, entry.second});
    return context;
}

// A select row presents labels, but providers receive their original ids.
// Keep this map local to the exact resolver snapshot shown in the form.
struct Choice {
    std::string fieldId;
    std::string rowId;
    std::optional<std::string> multiValue;
    Values labels;
};

struct Binding {
    std::string id;
    const Field* field;
    bool lookup;
};

std::string SelectionKey(const std::string& id) {
    if (id == "extensions") return "selectedExtension";
    if (id == "services") return "selectedService";
    if (id == "orchestrators") return "selectedOrchestrator";
    return {};
}
} // namespace

bool CanvasCoreModule::RunExtensionMenu(const std::string& startMenuId, std::string& outError, bool mouse,
                                        const std::function<bool()>& allowed) {
    outError.clear();
    if (!Runtime_) {
        outError = "CanvasCore runtime is not initialized.";
        return false;
    }
    if (!HasReloadedOnFirstUse_) {
        std::vector<Core::FJsonParseIssue> issues;
        ReloadMenuDefinitions(issues);
    }

    auto& registry = Core::ExtensionRegistry::Instance();
    const auto owner = Runtime_->GetMenuOwnerExtensionId(startMenuId);
    if (owner.empty()) {
        outError = "This menu has no registered owner.";
        return false;
    }
    auto destination = [&](const std::string& action) -> std::string {
        constexpr std::string_view prefix = "menu.goto:";
        const auto id = action.rfind(prefix, 0) == 0 ? action.substr(prefix.size()) : action;
        if (id == "menu.back") return id;
        CanvasCore::MenuSchema::FCanvasMenuDefinition target;
        if (id.empty() || Runtime_->GetMenuOwnerExtensionId(id) != owner || !GetMenuDefinition(id, target)) return {};
        return id;
    };
    auto config = LoadGlobalConfig();
    std::vector<std::string> history;
    std::unordered_map<std::string, Values> drafts;
    std::unordered_map<std::string, std::size_t> indices;
    std::string active = startMenuId;
    std::optional<Core::CanvasToastNotification> transient;
    std::uint64_t pendingAck = 0;
    auto expires = std::chrono::steady_clock::now();

    while (allowed()) {
        CanvasCore::FCanvasMenuRenderFrame frame;
        if (Runtime_->GetMenuOwnerExtensionId(active) != owner || !BuildMenuRenderFrame(active, 0, frame, outError))
            return false;
        const auto& menu = frame.Menu;
        auto* instance = registry.GetLoadedExtensionInstance(owner);
        auto* provider = dynamic_cast<Core::ICanvasMenuBodyProvider*>(instance);
        if (provider && provider->RunCanvasMenuBody(menu.Id, mouse)) {
            if (history.empty()) break;
            active = history.back();
            history.pop_back();
            continue;
        }
        auto& values = drafts[active];
        bool canApply = !menu.SubmitAction.empty();
        std::unordered_set<std::string> drivers;
        const auto selection = SelectionKey(menu.Id);
        if (!selection.empty()) drivers.insert(selection);
        for (const auto& section : menu.Sections)
            for (const auto& field : section.Fields) {
                if (!field.VisibleIfField.empty()) drivers.insert(field.VisibleIfField);
                if (field.RequirementBinding) {
                    for (const auto& param : field.RequirementBinding->ContextBindings)
                        if (!param.FromFieldId.empty()) drivers.insert(param.FromFieldId);
                }
                canApply |= Persistent(field);
                if (values.count(field.Id)) continue;
                Json stored;
                values[field.Id] = Persistent(field) && GetJsonPathValue(config, field.OutputKey, stored)
                                       ? Scalar(stored)
                                       : field.DefaultValue;
            }
        auto updateVisibility = [&] {
            if (!selection.empty())
                values[selection + "HasMenu"] = Runtime_->HasMenusForExtension(values[selection]) ? "true" : "false";
        };
        updateVisibility();

        Json rows = Json::array();
        std::unordered_map<std::string, const Field*> buttons;
        Values inputs;
        std::vector<Choice> choices;
        std::vector<Binding> bindings;
        std::string help =
            "Tab moves forward, Shift+Tab goes back. Enter selects an action. Esc returns to the previous menu.";
        std::string next;
        for (const auto& section : menu.Sections) {
            if (!section.Title.empty() || !section.Description.empty()) {
                rows.push_back({{"type", "text"}, {"label", section.Title}, {"value", section.Description}});
                help += "\n" + section.Title + "  " + section.Description;
            }
            for (const auto& field : section.Fields) {
                if (!field.VisibleIfField.empty() && values[field.VisibleIfField] != field.VisibleIfEquals) continue;
                if (!IsSecret(field) && !field.Description.empty())
                    help += "\n" + field.Label + "  " + field.Description;
                // Row ids are separate from schema identifiers and reserved commands.
                const auto row = "field-" + std::to_string(rows.size());
                const auto label = field.Label.empty() ? field.Id : field.Label;
                Json item{
                    {"id", row}, {"label", label}, {"description", field.Description}, {"secret", IsSecret(field)}};
                auto& value = values[field.Id];
                switch (field.Type) {
                case FieldType::ActionButton:
                    buttons.emplace(row, &field);
                    break;
                case FieldType::ProviderSelect:
                case FieldType::ProviderMultiSelect:
                case FieldType::Dropdown:
                case FieldType::RadioGroup:
                case FieldType::ToggleGroup: {
                    const auto options = ResolveFieldRequirement(active, field.Id, "canvascore", Context(values));
                    if (!options.Success || options.Options.empty()) {
                        item["type"] = "text";
                        item["value"] = options.ErrorMessage.empty() ? "No options available." : options.ErrorMessage;
                        value.clear();
                        break;
                    }
                    if (field.Type == FieldType::ProviderMultiSelect) {
                        std::istringstream selected(value);
                        std::unordered_set<std::string> checked;
                        for (std::string key; std::getline(selected, key, ',');)
                            checked.insert(key);
                        for (const auto& option : options.Options) {
                            const auto key = "field-" + std::to_string(rows.size());
                            item["id"] = key;
                            item["label"] = label + " / " +
                                            (IsSecret(field)        ? "••••"
                                             : option.Label.empty() ? option.Value
                                                                    : option.Label);
                            item["type"] = "toggle";
                            item["notify"] = drivers.count(field.Id) > 0;
                            item["value"] = checked.count(option.Value) ? "true" : "false";
                            rows.push_back(item);
                            choices.push_back({field.Id, key, option.Value, {}});
                        }
                        continue;
                    }
                    item["type"] = "select";
                    item["notify"] = drivers.count(field.Id) > 0;
                    Choice choice{field.Id, row, std::nullopt, {}};
                    for (const auto& option : options.Options) {
                        auto text = option.Label.empty() ? option.Value : option.Label;
                        while (choice.labels.count(text))
                            text += " · " + std::to_string(choice.labels.size());
                        choice.labels[text] = option.Value;
                        item["options"].push_back(text);
                        if (value == option.Value) item["value"] = text;
                    }
                    if (!item.contains("value")) {
                        item["value"] = item["options"].at(0);
                        value = options.Options.front().Value;
                    }
                    choices.push_back(std::move(choice));
                    break;
                }
                case FieldType::Bool:
                case FieldType::String:
                case FieldType::PasswordString:
                case FieldType::Integer:
                case FieldType::Float:
                case FieldType::SliderInt:
                case FieldType::SliderFloat:
                case FieldType::StructObject:
                    item["type"] = field.Type == FieldType::Bool ? "toggle" : "input";
                    if (field.Type == FieldType::Bool) value = value == "true" || value == "1" ? "true" : "false";
                    item["value"] = value;
                    item["notify"] = drivers.count(field.Id) > 0;
                    item["placeholder"] = field.Description;
                    inputs[row] = field.Id;
                    break;
                case FieldType::Separator:
                case FieldType::Spacer:
                    item["type"] = "text";
                    item["label"] = field.Type == FieldType::Separator ? "────────" : "";
                    break;
                case FieldType::CollapsibleSection:
                    buttons.emplace(row, &field);
                    break;
                default: {
                    item["type"] = "text";
                    bool lookup = false;
                    if (field.RequirementBinding && field.Type == FieldType::TerminalView) {
                        const auto resolved = ResolveFieldRequirement(active, field.Id, "canvascore", Context(values));
                        if (resolved.Success && !resolved.Options.empty()) value = resolved.Options.front().Value;
                        lookup =
                            field.RequirementBinding->Source == CanvasCore::MenuSchema::ECanvasProviderSource::Agent &&
                            field.RequirementBinding->Strategy ==
                                CanvasCore::MenuSchema::ECanvasResolverExecutionStrategy::RegistryLookup;
                    }
                    item["value"] = IsSecret(field) ? "" : value.empty() ? field.Description : value;
                    if (!IsSecret(field) &&
                        (!field.DataRequirementKey.empty() || field.RequirementBinding ||
                         field.Type == FieldType::ProgressGauge || field.Type == FieldType::DirectionalGauge ||
                         field.Type == FieldType::Spinner))
                        bindings.push_back({row, &field, lookup});
                    break;
                }
                }
                rows.push_back(std::move(item));
            }
        }
        if (canApply) rows.push_back({{"id", "apply"}, {"label", "Apply"}});
        rows.push_back({{"id", "refresh"}, {"label", "Refresh"}});
        rows.push_back({{"id", "back"}, {"label", "Back"}});
        rows.push_back({{"id", "quit"}, {"label", "Quit"}});
        Json model{{"title", menu.Title.empty() ? active : menu.Title},
                   {"subtitle", menu.Subtitle},
                   {"kind", "form"},
                   {"items", std::move(rows)},
                   {"index", indices[active]},
                   {"mouse", mouse},
                   {"help", help}};

        // Send only live labels on a tick. Rust keeps the cursor, current
        // controls and unfinished edits intact while the provider changes.
        auto* live = dynamic_cast<Core::ICanvasLiveFieldProvider*>(instance);
        auto update = [&](const Json&) -> Json {
            if (!allowed()) return {{"exit", "quit"}};
            const auto status = GetCanvasStatusPill();
            const auto now = std::chrono::steady_clock::now();
            Json patch{{"stats", status.ModeLabel + "   Peers " + std::to_string(status.ConnectedInstanceCount)}};
            for (const auto& binding : bindings) {
                const auto& field = *binding.field;
                const auto& key =
                    field.RequirementBinding ? field.RequirementBinding->RequirementKey : field.DataRequirementKey;
                std::string text;
                if (field.Type == FieldType::Spinner) {
                    const auto frameNo =
                        std::chrono::duration_cast<std::chrono::milliseconds>(now.time_since_epoch()).count() / 150;
                    text = std::string(1, "|/-\\"[frameNo % 4]);
                } else if (key == "core.progress.percent") {
                    const auto progress = Core::ProgressTracker::Read();
                    text = std::to_string(progress.percent) + "%  " + progress.phase;
                    patch["percent"] = progress.percent;
                } else {
                    if (live && !key.empty()) live->ReadCanvasLiveField(key, text);
                    if (text.empty() && binding.lookup) {
                        const auto result =
                            Runtime_->ResolveFieldRequirement(active, field.Id, "canvascore", Context(values));
                        if (result.Success && !result.Options.empty()) text = result.Options.front().Value;
                    }
                    if (field.Type == FieldType::ProgressGauge || field.Type == FieldType::DirectionalGauge) {
                        auto ratio = ParseDoubleOrDefault(text.empty() ? values[field.Id] : text, 0);
                        if (ratio > 1.) ratio /= 100.;
                        patch["percent"] = static_cast<int>(Clamp01(ratio) * 100);
                    }
                }
                if (!text.empty()) patch["text"][binding.id] = text;
            }
            if (now >= expires) transient.reset();
            {
                // Leave mandatory notifications queued until the user actually
                // confirms. A redraw, disconnect or failed terminal call cannot
                // acknowledge one, even when two providers chose the same id.
                std::lock_guard<std::mutex> lock(UiStateMutex_);
                const auto found = std::find_if(ToastQueue_.begin(), ToastQueue_.end(), [&](const auto& entry) {
                    return MenuIdMatches(entry.notification.TargetMenuId, active);
                });
                if (found != ToastQueue_.end() &&
                    (!transient || Priority(found->notification) > Priority(*transient))) {
                    transient = found->notification;
                    if (transient->bRequireAcknowledge) {
                        pendingAck = found->sequence;
                        return {{"exit", "acknowledge"}};
                    }
                    expires = now + std::chrono::milliseconds(transient->DisplayDurationMs);
                    ToastQueue_.erase(found);
                }
            }
            std::string message;
            const auto infos = GetCanvasPersistentInfos(active);
            for (std::size_t n = 0; n < std::min<std::size_t>(3, infos.size()); ++n) {
                const auto& info = infos[infos.size() - 1 - n];
                message += info.Code + "  " + info.Message + "\n";
            }
            if (transient) message = transient->Title + "  " + transient->Message + "\n" + message;
            patch["severity"] = transient ? static_cast<int>(transient->Severity) : (infos.empty() ? 0 : 2);
            patch["notice"] = message;
            return patch;
        };
        const auto response = Core::RunCanvas(model, update);
        if (!allowed()) break;
        const auto id = response.value("id", "");
        if (id == "quit") break;
        indices[active] = response.value("index", std::size_t{});
        const auto result = response.value("values", Json::object());
        for (const auto& [row, field] : inputs)
            if (result.contains(row)) values[field] = result.at(row).get<std::string>();
        std::unordered_set<std::string> seen;
        for (const auto& choice : choices) {
            if (choice.multiValue) {
                if (seen.insert(choice.fieldId).second) values[choice.fieldId].clear();
                if (result.value(choice.rowId, "") == "true") {
                    auto& csv = values[choice.fieldId];
                    if (!csv.empty()) csv += ",";
                    csv += *choice.multiValue;
                }
            } else if (result.contains(choice.rowId)) {
                const auto found = choice.labels.find(result.value(choice.rowId, ""));
                if (found != choice.labels.end()) values[choice.fieldId] = found->second;
            }
        }
        updateVisibility();
        if (id == "acknowledge" && transient && pendingAck) {
            const auto response =
                Core::RunCanvas({{"kind", "form"},
                                 {"title", transient->Title},
                                 {"subtitle", "Notification"},
                                 {"notice", transient->Message},
                                 {"severity", static_cast<int>(transient->Severity)},
                                 {"mouse", mouse},
                                 {"items",
                                  {{{"id", "confirm"},
                                    {"label", "Acknowledge"},
                                    {"description", "Esc leaves this menu and keeps the alert pending."}}}}},
                                [&](const Json&) -> Json {
                                    if (!allowed()) return {{"exit", "esc"}};
                                    PumpSignalNotifications();
                                    std::lock_guard<std::mutex> lock(UiStateMutex_);
                                    for (const auto& entry : ToastQueue_) {
                                        if (Priority(entry.notification) <= Priority(*transient)) break;
                                        if (MenuIdMatches(entry.notification.TargetMenuId, active))
                                            return {{"exit", "urgent"}};
                                    }
                                    return Json::object();
                                });
            if (!allowed()) break;
            const auto decision = response.value("id", "");
            if (decision == "confirm") {
                std::lock_guard<std::mutex> lock(UiStateMutex_);
                const auto found = std::find_if(ToastQueue_.begin(), ToastQueue_.end(),
                                                [&](const auto& entry) { return entry.sequence == pendingAck; });
                if (found != ToastQueue_.end()) ToastQueue_.erase(found);
            } else if (decision != "urgent")
                break;
            pendingAck = 0;
            transient.reset();
            continue;
        }
        if (id == "refresh") {
            std::vector<Core::FJsonParseIssue> issues;
            ReloadMenuDefinitions(issues);
            config = LoadGlobalConfig();
            continue;
        }
        if (id == "back" || id == "esc") {
            next = destination(menu.CancelAction);
            if (next.empty()) next = "menu.back";
        } else {
            const bool apply = id == "apply" && canApply;
            const auto button = buttons.find(id);
            if (!apply && button == buttons.end()) continue; // Updated dependent controls.
            if (!apply && button->second->Type == FieldType::CollapsibleSection) {
                Core::RunCanvas({{"kind", "message"},
                                 {"title", button->second->Label},
                                 {"notice", button->second->Description},
                                 {"mouse", mouse}});
                continue;
            }
            const auto& action = apply ? menu.SubmitAction : button->second->DefaultValue;
            if (!apply) values[button->second->Id] = action;
            auto notify = [&](std::string title, std::string message, bool success = false) {
                Core::CanvasToastNotification toast;
                toast.SourceExtensionId = owner;
                toast.TargetMenuId = NormalizeMenuId(active);
                toast.Title = std::move(title);
                toast.Message = std::move(message);
                toast.Severity =
                    success ? Core::CanvasNotificationSeverity::Success : Core::CanvasNotificationSeverity::Error;
                PublishCanvasToast(toast);
                transient.reset();
            };
            Json payload;
            if (apply) {
                std::string body, error;
                if (!BuildSubmitPayload(active, Context(values), body, error)) {
                    notify("CONFIG_SYNC_FAIL", error);
                    continue;
                }
                payload = Json::parse(body);
            }
            next = destination(action);
            Values updates;
            if (action == "invoke") {
                if (!selection.empty()) next = destination(Runtime_->GetDefaultMenuIdForExtension(values[selection]));
                if (next.empty()) notify("MENU_UNAVAILABLE", "No registered menu is available for this selection.");
            } else if (next.empty() && !action.empty() && action != "app.options.apply" &&
                       action.rfind("menu.", 0) != 0) {
                auto* handler = dynamic_cast<Core::IMenuActionProvider*>(instance);
                if (!handler) {
                    notify("ACTION_UNAVAILABLE", "The menu owner cannot handle this action.");
                    continue;
                }
                try {
                    if (!allowed()) break;
                    auto reply = handler->OnMenuAction({active, action, values});
                    if (!reply.Success) {
                        notify("ACTION_FAILED", reply.ErrorMessage.empty() ? "Action rejected." : reply.ErrorMessage);
                        continue;
                    }
                    updates = std::move(reply.ConfigUpdates);
                    for (const auto& [key, value] : updates)
                        values[key] = value;
                    next = destination(reply.NavigateToMenuId);
                } catch (const std::exception&) {
                    notify("ACTION_FAILED", "The extension could not complete this action.");
                    continue;
                }
            }
            if (apply && allowed()) {
                // Commit only explicitly persistent, non-secret fields after
                // the provider accepted the validated submission.
                bool changed = false;
                auto* options = Utils::CommandLineOptions::GetSingletonInstance();
                for (const auto& section : menu.Sections)
                    for (const auto& field : section.Fields) {
                        if (!Persistent(field)) continue;
                        Json newValue;
                        if (updates.count(field.Id))
                            newValue = updates.at(field.Id);
                        else if (!GetJsonPathValue(payload, field.OutputKey, newValue))
                            continue;
                        changed |= SetJsonPathValue(config, field.OutputKey, newValue);
                        if (options->IsOptionRegistered(field.Id))
                            options->SetOptionValue(field.Id, Scalar(newValue));
                        else if (options->IsOptionRegistered(field.OutputKey))
                            options->SetOptionValue(field.OutputKey, Scalar(newValue));
                    }
                if (changed) SaveGlobalConfig(config);
                notify("CONFIG_SYNC_OK", "Submitted the validated changes.", true);
            }
        }

        if (next == "menu.back") {
            if (history.empty()) break;
            active = history.back();
            history.pop_back();
        } else if (!next.empty() && next != active) {
            history.push_back(active);
            active = next;
        } else
            continue;
        transient.reset();
    }
    return true;
}

Core::CanvasStatusPillSnapshot CanvasCoreModule::GetCanvasStatusPill() const {
    PumpSignalNotifications();

    Core::CanvasStatusPillSnapshot status;
    status.ModeLabel = "UNKNOWN";
    status.ConnectedInstanceCount = 0;
    status.ProviderId = "none";
    status.Summary = "No instance connectivity provider is active.";

    std::string providerId;
    const auto* provider = ResolveConnectivityProvider(providerId);
    if (!provider) {
        return status;
    }

    try {
        Core::NovaInstanceConnectivitySnapshot snapshot = provider->GetInstanceConnectivitySnapshot();
        if (!providerId.empty() && snapshot.ProviderId.empty()) {
            snapshot.ProviderId = providerId;
        }

        status.ModeLabel = ToCanvasModeLabel(snapshot.Role);
        status.ConnectedInstanceCount = std::max(0, snapshot.ConnectedInstanceCount);
        status.ProviderId = snapshot.ProviderId.empty() ? providerId : snapshot.ProviderId;
        if (status.ProviderId.empty()) {
            status.ProviderId = "unknown";
        }

        if (snapshot.Summary.empty()) {
            status.Summary = status.ModeLabel + " mode with " +
                             std::to_string(status.ConnectedInstanceCount) +
                             " connected instance(s).";
        } else {
            status.Summary = snapshot.Summary;
        }
    } catch (const std::exception& ex) {
        NOVA_LOG((std::string("[CanvasCore] Connectivity snapshot failed: ") + ex.what()).c_str(), LogType::Warning);
        status.ProviderId = providerId.empty() ? "unknown" : providerId;
        status.Summary = "Connectivity provider failed to report a snapshot.";
    } catch (...) {
        NOVA_LOG("[CanvasCore] Connectivity snapshot failed due to unknown exception", LogType::Warning);
        status.ProviderId = providerId.empty() ? "unknown" : providerId;
        status.Summary = "Connectivity provider failed to report a snapshot.";
    }

    return status;
}

std::vector<Core::CanvasToastNotification> CanvasCoreModule::ConsumeCanvasToastsForMenu(
    const std::string& menuId,
    const std::size_t maxCount) const {
    PumpSignalNotifications();

    std::vector<Core::CanvasToastNotification> out;
    std::lock_guard<std::mutex> lock(UiStateMutex_);

    std::size_t allowed = maxCount;
    if (allowed == 0 || allowed > ToastQueue_.size()) {
        allowed = ToastQueue_.size();
    }

    auto it = ToastQueue_.begin();
    while (it != ToastQueue_.end() && out.size() < allowed) {
        if (!MenuIdMatches(it->notification.TargetMenuId, menuId)) {
            ++it;
            continue;
        }

        out.push_back(std::move(it->notification));
        it = ToastQueue_.erase(it);
    }

    return out;
}

std::vector<Core::CanvasToastNotification> CanvasCoreModule::ConsumeCanvasToasts(const std::size_t maxCount) const {
    return ConsumeCanvasToastsForMenu("", maxCount);
}

std::vector<Core::CanvasPersistentInfoWidget> CanvasCoreModule::GetCanvasPersistentInfos(const std::string& menuId) const {
    PumpSignalNotifications();

    std::vector<Core::CanvasPersistentInfoWidget> out;
    std::lock_guard<std::mutex> lock(UiStateMutex_);

    auto appendEntries = [&](const std::string& key) {
        const auto match = PersistentInfosByMenu_.find(key);
        if (match == PersistentInfosByMenu_.end()) {
            return;
        }

        out.insert(out.end(), match->second.begin(), match->second.end());
    };

    if (menuId.empty()) {
        for (const auto& entry : PersistentInfosByMenu_) {
            out.insert(out.end(), entry.second.begin(), entry.second.end());
        }
        return out;
    }

    const std::string normalizedMenuId = NormalizeMenuId(menuId);
    if (normalizedMenuId != kGlobalCanvasMenuId) {
        appendEntries(kGlobalCanvasMenuId);
    }
    appendEntries(normalizedMenuId);

    return out;
}

void CanvasCoreModule::PublishCanvasToast(const Core::CanvasToastNotification& toast) {
    QueueToast(toast);
}

void CanvasCoreModule::PumpSignalNotifications() const {
    const auto* signalBus = ResolveSignalNotificationBus();
    if (!signalBus) {
        return;
    }

    std::uint64_t afterSequence = 0;
    {
        std::lock_guard<std::mutex> lock(UiStateMutex_);
        afterSequence = LastObservedSignalSequence_;
    }

    std::uint64_t latestSequence = afterSequence;
    const auto notifications = signalBus->ConsumeSignalNotifications(afterSequence, 32, latestSequence);
    if (notifications.empty() && latestSequence <= afterSequence) {
        return;
    }

    std::lock_guard<std::mutex> lock(UiStateMutex_);
    const auto alreadySeen = LastObservedSignalSequence_;
    if (latestSequence > LastObservedSignalSequence_) {
        LastObservedSignalSequence_ = latestSequence;
    }

    for (const auto& envelope : notifications) {
        // Another consumer may have processed this batch outside the lock.
        if (envelope.Sequence <= alreadySeen) continue;
        const auto& signal = envelope.Notification;
        const bool routeToToast = signal.Channel.empty() ||
                                  signal.Channel == "canvas.toast" ||
                                  signal.Channel == "canvas.menu.issue";
        const bool routeToPersistentInfo = signal.Persistent || signal.Channel == "canvas.menu.issue";

        if (signal.Channel == Core::SignalChannels::UiControl && signal.Title == Core::SignalTitles::ForceRefresh) {
            // The active Rust view polls the live fields on its next tick.
            continue;
        }

        if (routeToPersistentInfo) {
            const std::string menuId = NormalizeMenuId(signal.TargetMenuId);
            const std::string code = signal.Code.empty() ? "SignalNotification" : signal.Code;
            const std::string source = signal.SourceExtensionId.empty() ? "signalcore" : signal.SourceExtensionId;
            const std::string message = signal.Message.empty() ? signal.Title : signal.Message;

            if (!message.empty()) {
                const std::string dedupKey = BuildPersistentInfoDedupKey(
                    menuId,
                    signal.TargetFieldId,
                    code,
                    message,
                    source);

                if (PersistentInfoKeys_.insert(dedupKey).second) {
                    auto& bucket = PersistentInfosByMenu_[menuId];

                    Core::CanvasPersistentInfoWidget widget;
                    widget.Id = "canvas-info-" + std::to_string(++RuntimeNotificationCounter_);
                    widget.MenuId = menuId;
                    widget.FieldId = signal.TargetFieldId;
                    widget.Code = code;
                    widget.Source = source;
                    widget.Message = message;
                    widget.CreatedAtUtc = signal.CreatedAtUtc.empty() ? NowUtcIso8601() : signal.CreatedAtUtc;
                    bucket.push_back(std::move(widget));

                    while (bucket.size() > kMaxPersistentInfosPerMenu) {
                        const auto dropped = bucket.front();
                        PersistentInfoKeys_.erase(BuildPersistentInfoDedupKey(
                            dropped.MenuId,
                            dropped.FieldId,
                            dropped.Code,
                            dropped.Message,
                            dropped.Source));
                        bucket.erase(bucket.begin());
                    }
                }
            }
        }

        if (!routeToToast) {
            continue;
        }

        Core::CanvasToastNotification toast;
        toast.Id = "signal-" + std::to_string(envelope.Sequence);
        toast.SourceExtensionId = signal.SourceExtensionId.empty() ? "signalcore" : signal.SourceExtensionId;
        toast.SourceInstanceId = signal.SourceInstanceId;
        toast.TargetMenuId = signal.TargetMenuId;
        toast.TargetFieldId = signal.TargetFieldId;
        toast.Title = signal.Title.empty() ? "Signal" : signal.Title;
        toast.Message = signal.Message.empty() ? signal.Code : signal.Message;
        toast.Severity = ToCanvasSeverity(signal.Severity);
        toast.CreatedAtUtc = signal.CreatedAtUtc.empty() ? NowUtcIso8601() : signal.CreatedAtUtc;
        toast.DisplayDurationMs = signal.Persistent ? 7000 : 4200;

        if (!toast.Message.empty()) {
            QueueToastLocked(std::move(toast));
        }
    }
}

void CanvasCoreModule::QueueToastLocked(Core::CanvasToastNotification toast) const {
    const auto sequence = ++RuntimeNotificationCounter_;
    if (toast.Id.empty()) toast.Id = "canvas-toast-" + std::to_string(sequence);
    if (toast.Severity == Core::CanvasNotificationSeverity::Critical) toast.bRequireAcknowledge = true;

    if (toast.CreatedAtUtc.empty()) {
        toast.CreatedAtUtc = NowUtcIso8601();
    }

    if (toast.DisplayDurationMs <= 0) {
        toast.DisplayDurationMs = 4200;
    }

    // Stable ordering preserves arrival order at equal severity. At capacity
    // prefer dropping a low-priority transient to evicting a pending alert.
    const auto position = std::find_if(ToastQueue_.begin(), ToastQueue_.end(),
        [&](const auto& entry) { return Priority(entry.notification) < Priority(toast); });
    ToastQueue_.insert(position, QueuedToast{sequence, std::move(toast)});
    if (ToastQueue_.size() > kMaxCanvasToastQueueSize) {
        const auto last = std::find_if(ToastQueue_.rbegin(), ToastQueue_.rend(),
            [](const auto& entry) { return !entry.notification.bRequireAcknowledge; });
        if (last == ToastQueue_.rend()) ToastQueue_.pop_back();
        else ToastQueue_.erase(std::prev(last.base()));
    }
}

void CanvasCoreModule::QueueToast(Core::CanvasToastNotification toast) const {
    std::lock_guard<std::mutex> lock(UiStateMutex_);
    QueueToastLocked(std::move(toast));
}

void CanvasCoreModule::RecordPersistentInfo(const std::string& menuId,
                                            const std::string& fieldId,
                                            const std::string& code,
                                            const std::string& message,
                                            const std::string& source) const {
    if (message.empty()) {
        return;
    }

    const std::string normalizedMenuId = NormalizeMenuId(menuId);
    const std::string normalizedCode = code.empty() ? "CanvasRuntimeInfo" : code;
    const std::string normalizedSource = source.empty() ? "canvascore" : source;

    const std::string dedupKey = BuildPersistentInfoDedupKey(
        normalizedMenuId,
        fieldId,
        normalizedCode,
        message,
        normalizedSource);

    std::lock_guard<std::mutex> lock(UiStateMutex_);
    if (!PersistentInfoKeys_.insert(dedupKey).second) {
        return;
    }

    auto& bucket = PersistentInfosByMenu_[normalizedMenuId];

    Core::CanvasPersistentInfoWidget info;
    info.Id = "canvas-info-" + std::to_string(++RuntimeNotificationCounter_);
    info.MenuId = normalizedMenuId;
    info.FieldId = fieldId;
    info.Code = normalizedCode;
    info.Source = normalizedSource;
    info.Message = message;
    info.CreatedAtUtc = NowUtcIso8601();
    bucket.push_back(std::move(info));

    while (bucket.size() > kMaxPersistentInfosPerMenu) {
        const auto dropped = bucket.front();
        PersistentInfoKeys_.erase(BuildPersistentInfoDedupKey(
            dropped.MenuId,
            dropped.FieldId,
            dropped.Code,
            dropped.Message,
            dropped.Source));
        bucket.erase(bucket.begin());
    }
}

void CanvasCoreModule::ClearPersistentInfosForField(const std::string& menuId, const std::string& fieldId) const {
    const std::string normalizedMenuId = NormalizeMenuId(menuId);

    std::lock_guard<std::mutex> lock(UiStateMutex_);
    const auto match = PersistentInfosByMenu_.find(normalizedMenuId);
    if (match == PersistentInfosByMenu_.end()) {
        return;
    }

    auto& bucket = match->second;
    auto iter = bucket.begin();
    while (iter != bucket.end()) {
        const bool remove = fieldId.empty() || iter->FieldId == fieldId;
        if (!remove) {
            ++iter;
            continue;
        }

        PersistentInfoKeys_.erase(BuildPersistentInfoDedupKey(
            iter->MenuId,
            iter->FieldId,
            iter->Code,
            iter->Message,
            iter->Source));
        iter = bucket.erase(iter);
    }

    if (bucket.empty()) {
        PersistentInfosByMenu_.erase(match);
    }
}

void CanvasCoreModule::ClearPersistentInfosForMenu(const std::string& menuId) const {
    const std::string normalizedMenuId = NormalizeMenuId(menuId);

    std::lock_guard<std::mutex> lock(UiStateMutex_);
    const auto match = PersistentInfosByMenu_.find(normalizedMenuId);
    if (match == PersistentInfosByMenu_.end()) {
        return;
    }

    for (const auto& entry : match->second) {
        PersistentInfoKeys_.erase(BuildPersistentInfoDedupKey(
            entry.MenuId,
            entry.FieldId,
            entry.Code,
            entry.Message,
            entry.Source));
    }

    PersistentInfosByMenu_.erase(match);
}

#undef CANVASCORE_CABI_EXPORT

#ifdef CanvasCore_EXPORTS
NOVA_DECLARE_MODULE_FACTORY(CANVASCORE_API, CanvasCoreModule)
#endif
