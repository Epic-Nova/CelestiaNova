#pragma once

#include "Core/ExtensionRegistry.h"
#include "Core/ProgressTracker.h"
#include "ExtensionSpecific/IInstanceConnectivityProvider.h"
#include "ExtensionSpecific/ISignalCoreSurfaces.h"

#include <chrono>
#include <string>
#include <vector>

namespace NexusCore {

struct RecentSignals {
    std::uint64_t LatestSequence = 0;
    std::vector<Core::SignalNotificationEnvelope> Notifications;
};

struct DaemonStatusObservation {
    std::vector<Core::ExtensionStatusSnapshot> Extensions;
    Core::NovaProgressSnapshot Progress;
    Core::NovaInstanceConnectivitySnapshot Connectivity;
    std::vector<std::string> HealthEndpoints;
    std::vector<std::string> ContentEndpoints;
    std::vector<std::string> ServiceCapabilities;
    std::vector<std::string> ContentPacks;
    std::vector<std::string> TelemetryStreams;
    RecentSignals Signals;
};

RecentSignals ObserveRecentSignals(const Core::ISignalNotificationBus& bus);
std::string BuildDaemonStatus(const DaemonStatusObservation& observation, std::chrono::system_clock::time_point observedAt);

} // namespace NexusCore
