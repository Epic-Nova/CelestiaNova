#include "DaemonStatusSnapshot.h"

#include <algorithm>
#include <chrono>
#include <limits>
#include <stdexcept>
#include <string>
#include <vector>

#include <json.hpp>

namespace {
using Json = nlohmann::json;
using namespace std::chrono;

void Require(bool condition, const char* message) {
    if (!condition) throw std::runtime_error(message);
}

Core::SignalNotificationEnvelope Notification(std::uint64_t sequence, const char* channel = "signal.lifecycle", const char* target = "") {
    Core::SignalNotificationEnvelope envelope;
    envelope.Sequence = sequence;
    envelope.Notification.Channel = channel;
    envelope.Notification.SourceExtensionId = "signalcore";
    envelope.Notification.TargetInstanceId = target;
    envelope.Notification.CreatedAtUtc = "2026-11-28T19:00:00Z";
    envelope.Notification.Message = "private-test-substitution";
    envelope.Notification.Title = "private-test-substitution";
    return envelope;
}

class MemorySignalBus final : public Core::ISignalNotificationBus {
public:
    void PublishSignalNotification(const Core::SignalNotification&) override {}

    std::vector<Core::SignalNotificationEnvelope> ConsumeSignalNotifications(
        std::uint64_t after, std::size_t maximum, std::uint64_t& latest) const override {
        Require(maximum > 0 && maximum <= 32, "observation must request a bounded event window");
        latest = 90;
        std::vector<Core::SignalNotificationEnvelope> result;
        if (after == std::numeric_limits<std::uint64_t>::max()) return result;
        for (std::uint64_t sequence = after + 1; sequence <= latest && result.size() < maximum; ++sequence) {
            result.push_back(Notification(sequence));
        }
        return result;
    }
};

void SnapshotIncludesCurrentTypedStatus() {
    NexusCore::DaemonStatusObservation input;
    input.Extensions = {
        {"novaapiservice", "Nova API Service", "private-test-substitution", "0.1.0", "/private-test-substitution/role.json",
         true, true, "healthy", "private-test-substitution", "2026-11-28T19:00:00Z"},
        {"disabled", "Disabled", {}, {}, {}, false, false, "healthy", "private-test-substitution", {}},
        {"agent", "Agent", {}, "0.1.0", {}, true, false, "healthy", {}, {}},
    };
    input.Progress = {"cli-dispatch", "celest", "Dispatching private-test-substitution", 120, true, false};
    input.Connectivity = {"meshcore", Core::NovaInstanceConnectivityRole::Client, 1, "Verified local container: private-test-substitution"};
    input.HealthEndpoints = {"/api/v1/health", "/api/v1/health", "/../private-test-substitution",
                             "//private-test-substitution", "/api/v1/status?credential=private-test-substitution"};
    input.ServiceCapabilities = {"status.snapshot", "Bearer private-test-substitution"};
    input.ContentPacks = {"AuthAPI"};
    input.Signals.LatestSequence = 11;
    input.Signals.Notifications = {Notification(8), Notification(9, Core::SignalChannels::UiControl), Notification(10, "signal.lifecycle", "peer"), Notification(11)};

    const auto encoded = NexusCore::BuildDaemonStatus(input, sys_days{2026y / November / 28} + hours(19));
    const auto snapshot = Json::parse(encoded);
    Require(snapshot.at("schema") == "celestianova.daemon-status.v1", "daemon status schema changed");
    Require(snapshot.at("generatedAtUtc") == "2026-11-28T19:00:00Z", "collection timestamp is stale");
    const auto& inventory = snapshot.at("extensions");
    Require(inventory.at("summary").at("totalExtensions") == 3 && inventory.at("summary").at("loadedExtensions") == 2,
            "inventory counts are invalid");
    const auto& entries = inventory.at("extensions");
    Require(entries.at(0).at("id") == "novaapiservice" && entries.at(0).at("health").at("status") == "healthy",
            "an observed service must appear healthy");
    Require(entries.at(1).at("health").at("status") == "unloaded" && entries.at(2).at("health").at("status") == "unknown",
            "unloaded and unmeasured entries must not appear healthy");
    Require(snapshot.at("progress").at("operationId") == "cli-dispatch" && snapshot.at("progress").at("percent") == 100,
            "progress must carry the active operation in bounds");
    Require(snapshot.at("connectivity").at("role") == "client" && snapshot.at("connectivity").at("connectedInstanceCount") == 1,
            "the Mesh connectivity result was not reported");
    Require(snapshot.at("capabilities").at("healthEndpoints") == Json::array({"/api/v1/health"}),
            "capability routes must be unique and local paths");
    Require(snapshot.at("capabilities").at("contentPacks") == Json::array({"AuthAPI"}), "content inventory missing");
    Require(snapshot.at("signals").size() == 2 && snapshot.at("signals").at(1).at("sequence") == 11,
            "status must omit UI control and targeted notifications");
    Require(encoded.find("private-test-substitution") == std::string::npos && encoded.find("descriptorPath") == std::string::npos,
            "sensitive free-form fields escaped the projection");
}

void ObservationAndProjectionAreBounded() {
    const MemorySignalBus bus;
    NexusCore::DaemonStatusObservation input;
    input.Signals = NexusCore::ObserveRecentSignals(bus);
    Require(input.Signals.LatestSequence == 90 && input.Signals.Notifications.size() == 32, "event window size is invalid");
    Require(input.Signals.Notifications.front().Sequence == 59 && input.Signals.Notifications.back().Sequence == 90,
            "the daemon should report the newest visible event window");

    for (std::size_t index = 0; index < 200; ++index) {
        const auto suffix = std::to_string(index);
        Core::ExtensionStatusSnapshot extension;
        extension.id = "ext-" + suffix;
        extension.name = std::string(500, 'X');
        input.Extensions.push_back(extension);
        input.ContentEndpoints.push_back("/api/v1/content/" + suffix);
    }
    const auto encoded = NexusCore::BuildDaemonStatus(input, sys_days{2026y / November / 28});
    const auto snapshot = Json::parse(encoded);
    const auto& inventory = snapshot.at("extensions");
    const auto& extensions = inventory.at("extensions");
    Require(extensions.size() == 128 && inventory.at("summary").at("omittedExtensions") == 72, "inventory omissions not reported");
    Require(extensions.at(0).at("name") == "ext-0" && snapshot.at("capabilities").at("contentEndpoints").size() == 64,
            "display and declaration caps are invalid");
    Require(snapshot.at("signalsLatestSequence") == 90 && encoded.size() < 128 * 1024, "status exceeds the expected envelope");
}
} // namespace

int main() {
    SnapshotIncludesCurrentTypedStatus();
    ObservationAndProjectionAreBounded();
}
