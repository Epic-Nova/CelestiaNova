#include "DaemonStatusSnapshot.h"

#include <algorithm>
#include <ctime>
#include <iomanip>
#include <limits>
#include <set>
#include <sstream>
#include <string_view>

#include <json.hpp>

namespace NexusCore {
namespace {

using Json = nlohmann::json;
constexpr std::size_t MaxExtensions = 128;
constexpr std::size_t MaxDeclarations = 64;
constexpr std::size_t MaxSignals = 32;
constexpr std::size_t MaxIdentifierLength = 80;
constexpr std::size_t MaxRouteLength = 160;

bool IsDigit(char value) {
    return value >= '0' && value <= '9';
}

bool IsIdentifierCharacter(char value) {
    return (value >= 'a' && value <= 'z') || (value >= 'A' && value <= 'Z')
        || IsDigit(value) || value == '-' || value == '_' || value == '.';
}

bool IsIdentifier(std::string_view value, bool allowColon = false) {
    return !value.empty() && value.size() <= MaxIdentifierLength
        && std::all_of(value.begin(), value.end(), [allowColon](char character) {
            return IsIdentifierCharacter(character) || (allowColon && character == ':');
        });
}

bool IsRoute(std::string_view value) {
    if (value.empty() || value.front() != '/' || value.size() > MaxRouteLength) return false;
    const auto finalSegment = value.substr(value.rfind('/') + 1);
    return finalSegment != "." && finalSegment != ".."
        && value.find("//") == std::string_view::npos && value.find("/../") == std::string_view::npos
        && value.find("/./") == std::string_view::npos
        && std::all_of(value.begin(), value.end(), [](char character) {
            return IsIdentifierCharacter(character) || character == '/';
        });
}

bool IsDisplayName(std::string_view name) {
    return !name.empty() && name.size() <= MaxIdentifierLength
        && std::all_of(name.begin(), name.end(), [](char character) {
            const auto byte = static_cast<unsigned char>(character);
            return byte >= 32 && byte != 127;
        });
}

std::string UtcTimestamp(std::chrono::system_clock::time_point timestamp) {
    const auto seconds = std::chrono::system_clock::to_time_t(timestamp);
    std::tm utc{};
#if defined(_WIN32)
    if (gmtime_s(&utc, &seconds) != 0) return {};
#else
    if (!gmtime_r(&seconds, &utc)) return {};
#endif
    std::ostringstream stream;
    stream << std::put_time(&utc, "%Y-%m-%dT%H:%M:%SZ");
    return stream.str();
}

Json RecordedUtc(std::string_view value) {
    constexpr std::string_view shape = "0000-00-00T00:00:00Z";
    if (value.size() != shape.size()) return nullptr;
    for (std::size_t index = 0; index < shape.size(); ++index) {
        if (shape[index] == '0' ? !IsDigit(value[index]) : value[index] != shape[index]) return nullptr;
    }
    return value;
}

Json Declarations(const std::vector<std::string>& values, bool routes) {
    std::set<std::string_view> bounded;
    for (const auto& value : values) {
        if (bounded.size() == MaxDeclarations) break;
        if (routes ? IsRoute(value) : IsIdentifier(value)) bounded.insert(value);
    }
    return bounded;
}

std::string_view HealthStatus(const Core::ExtensionStatusSnapshot& extension) {
    if (!extension.loaded) return "unloaded";
    if (extension.exposesCapabilityProvider &&
        (extension.healthStatus == "healthy" || extension.healthStatus == "degraded" || extension.healthStatus == "unhealthy")) {
        return extension.healthStatus;
    }
    return "unknown";
}

Json Extensions(const std::vector<Core::ExtensionStatusSnapshot>& values, const std::string& timestamp) {
    Json inventory = Json::array();
    std::size_t loaded = 0;
    std::size_t capable = 0;
    for (const auto& extension : values) {
        loaded += extension.loaded;
        capable += extension.loaded && extension.exposesCapabilityProvider;
        if (inventory.size() == MaxExtensions || !IsIdentifier(extension.id)) continue;
        const auto status = HealthStatus(extension);
        inventory.push_back({
            {"id", extension.id},
            {"name", IsDisplayName(extension.name) ? extension.name : extension.id},
            {"version", IsIdentifier(extension.version) ? extension.version : ""},
            {"loaded", extension.loaded},
            {"exposesCapabilityProvider", extension.loaded && extension.exposesCapabilityProvider},
            {"health", {{"status", status}, {"updatedAtUtc", extension.loaded ? RecordedUtc(extension.healthUpdatedAtUtc) : Json(nullptr)}}},
        });
    }
    const auto visible = inventory.size();
    return {
        {"generatedAtUtc", timestamp},
        {"summary", {
            {"totalExtensions", values.size()}, {"loadedExtensions", loaded}, {"capabilityProviders", capable},
            {"omittedExtensions", values.size() - visible},
        }},
        {"extensions", std::move(inventory)},
    };
}

std::string_view RoleName(Core::NovaInstanceConnectivityRole role) {
    using Role = Core::NovaInstanceConnectivityRole;
    switch (role) {
        case Role::Standalone: return "standalone";
        case Role::Host: return "host";
        case Role::Client: return "client";
        case Role::Unknown: return "unknown";
    }
    return "unknown";
}

std::string_view SeverityName(Core::SignalNotificationSeverity severity) {
    using Severity = Core::SignalNotificationSeverity;
    switch (severity) {
        case Severity::Info: return "info";
        case Severity::Success: return "success";
        case Severity::Warning: return "warning";
        case Severity::Error: return "error";
        case Severity::Critical: return "critical";
    }
    return "unknown";
}

Json Signals(const RecentSignals& signals) {
    Json events = Json::array();
    for (const auto& envelope : signals.Notifications) {
        if (events.size() == MaxSignals) break;
        const auto& event = envelope.Notification;
        if (envelope.Sequence == 0 || envelope.Sequence > signals.LatestSequence
            || event.Channel == Core::SignalChannels::UiControl || !IsIdentifier(event.Channel)
            || !IsIdentifier(event.SourceExtensionId) || !event.TargetInstanceId.empty()
            || !event.TargetMenuId.empty() || !event.TargetFieldId.empty()) {
            continue;
        }
        events.push_back({
            {"sequence", envelope.Sequence}, {"channel", event.Channel}, {"sourceExtensionId", event.SourceExtensionId},
            {"severity", SeverityName(event.Severity)}, {"createdAtUtc", RecordedUtc(event.CreatedAtUtc)},
        });
    }
    return events;
}

} // namespace

RecentSignals ObserveRecentSignals(const Core::ISignalNotificationBus& bus) {
    RecentSignals observed;
    // A cursor beyond any sequence reads the head without copying notification content.
    bus.ConsumeSignalNotifications(std::numeric_limits<std::uint64_t>::max(), 1, observed.LatestSequence);
    if (observed.LatestSequence > 0) {
        const auto cursor = observed.LatestSequence > MaxSignals ? observed.LatestSequence - MaxSignals : 0;
        std::uint64_t latestAtRead = 0;
        observed.Notifications = bus.ConsumeSignalNotifications(cursor, MaxSignals, latestAtRead);
    }
    return observed;
}

std::string BuildDaemonStatus(const DaemonStatusObservation& observation, std::chrono::system_clock::time_point observedAt) {
    const auto timestamp = UtcTimestamp(observedAt);
    const auto& progress = observation.Progress;
    const auto& connectivity = observation.Connectivity;
    const bool knownOperation = IsIdentifier(progress.operationId, true) && IsIdentifier(progress.owner);
    std::string_view phase = "Idle";
    if (knownOperation) {
        phase = progress.failed ? "Operation failed" : "Operation finished";
        if (progress.active) phase = "Operation in progress";
    }
    return Json{
        {"schema", "celestianova.daemon-status.v1"},
        {"generatedAtUtc", timestamp},
        {"extensions", Extensions(observation.Extensions, timestamp)},
        {"progress", {
            {"operationId", knownOperation ? progress.operationId : ""},
            {"owner", knownOperation ? progress.owner : ""},
            {"phase", phase},
            {"percent", knownOperation ? std::clamp(progress.percent, 0, 100) : 0},
            {"active", knownOperation && progress.active},
            {"failed", knownOperation && progress.failed},
        }},
        {"connectivity", {
            {"providerId", IsIdentifier(connectivity.ProviderId) ? connectivity.ProviderId : ""},
            {"role", RoleName(connectivity.Role)},
            {"connectedInstanceCount", std::max(0, connectivity.ConnectedInstanceCount)},
        }},
        {"capabilities", {
            {"healthEndpoints", Declarations(observation.HealthEndpoints, true)},
            {"contentEndpoints", Declarations(observation.ContentEndpoints, true)},
            {"serviceCapabilities", Declarations(observation.ServiceCapabilities, false)},
            {"contentPacks", Declarations(observation.ContentPacks, false)},
            {"telemetryStreams", Declarations(observation.TelemetryStreams, false)},
        }},
        {"signals", Signals(observation.Signals)},
        {"signalsLatestSequence", observation.Signals.LatestSequence},
    }.dump(-1, ' ', false, Json::error_handler_t::replace);
}

} // namespace NexusCore
