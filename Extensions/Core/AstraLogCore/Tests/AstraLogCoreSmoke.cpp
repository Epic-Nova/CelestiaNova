#include "AstraLogCore.h"

#include <algorithm>
#include <cassert>
#include <limits>
#include <thread>

int main() {
    {
        AstraLogCoreModule unavailable;
        int other = 0;
        assert(Core::NovaLogMetadata::Attach(&other, [](void*, Core::LogType) {}));
        unavailable.StartupModule();
        assert(unavailable.GetHealthSnapshot().status == "degraded");
        assert(unavailable.GetHealthSnapshot().summary.find("NovaLog metadata unavailable") != std::string::npos);
        unavailable.ShutdownModule();
        assert(!Core::NovaLogMetadata::Attach(&unavailable, [](void*, Core::LogType) {}));
        Core::NovaLogMetadata::Detach(&other);
    }

    AstraLogCoreModule collector;
    assert(collector.GetHealthSnapshot().status == "unknown");
    collector.StartupModule();
    assert(!collector.IsAuthoritative());
    assert(collector.GetHealthSnapshot().status == "healthy");
    assert(collector.GetHealthSnapshot().summary.find("NovaLog metadata attached") != std::string::npos);

    AstraLog::FLogEntry fixture{
        "fixture-sensitive-instance", "fixture-sensitive-extension", "fixture-sensitive-time",
        "FatalError", "fixture-sensitive-payload\r\n" + std::string(500000, 'x'), false
    };
    collector.IngestLogEntry(fixture);
    const auto recent = collector.GetRecentEntries(1);
    assert(recent.size() == 1);
    assert(recent.front().SourceInstanceId == "local");
    assert(recent.front().SourceExtensionId == "local-extension");
    assert(recent.front().CreatedAtUtc.size() == 20);
    assert(recent.front().Severity == "Fatal");
    assert(recent.front().Message == "[redacted]");
    std::string liveStatus;
    assert(collector.ReadCanvasLiveField("astralog.local.status", liveStatus));
    assert(liveStatus.find("Buffered 2") != std::string::npos);
    assert(liveStatus.find("(Fatal)") != std::string::npos);
    assert(liveStatus.find("fixture-sensitive") == std::string::npos);
    assert(!collector.ReadCanvasLiveField("astralog.local.unknown", liveStatus));
    fixture.IsRemote = true;
    collector.IngestLogEntry(fixture);
    fixture.IsRemote = false;
    fixture.Severity = "fixture-sensitive-invalid-severity";
    collector.IngestLogEntry(fixture);
    assert(collector.GetRecentEntries().size() == 2);

    const AstraLog::FLogEntry event{"remote-name", "unknown", "unset", "Warning", "fixture-sensitive-payload", false};
    std::vector<std::thread> writers;
    for (unsigned worker = 0; worker < 8; ++worker) {
        writers.emplace_back([&] {
            for (unsigned count = 0; count < 600; ++count) collector.IngestLogEntry(event);
        });
    }
    assert(!collector.OnMenuAction({"astralogcore::collector", "astralog.local.unknown", {}}).Success);
    assert(collector.OnMenuAction({"astralogcore::collector", "astralog.local.flush", {}}).Success);
    for (auto& writer : writers) writer.join();
    assert(collector.GetRecentEntries(std::numeric_limits<std::size_t>::max()).size() == 4096);
    const auto health = collector.GetHealthSnapshot();
    assert(health.status == "healthy");
    assert(health.summary.find("evicted 706, rejected 2") != std::string::npos);
    assert(health.summary.find("Last local snapshot succeeded") != std::string::npos);
    assert(collector.ReadCanvasLiveField("astralog.local.recent", liveStatus));
    assert(std::count(liveStatus.begin(), liveStatus.end(), '\n') == 9);
    assert(liveStatus.find(" | Warning | local-extension") != std::string::npos);
    assert(liveStatus.find("fixture-sensitive") == std::string::npos);
    collector.ShutdownModule();
    const auto shutdown = collector.GetRecentEntries(1);
    assert(shutdown.front().Message == "collector stopped");
    const auto size = collector.GetRecentEntries().size();
    collector.IngestLogEntry(event);
    assert(collector.GetRecentEntries().size() == size);
    assert(collector.GetRecentEntries(1).front().Message == "collector stopped");
}
