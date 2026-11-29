#include "HostTelemetry.h"

#include <fstream>
#include <sstream>
#include <string_view>
#include <utility>

#ifdef _WIN32
#  ifndef NOMINMAX
#    define NOMINMAX
#  endif
#  include <winsock2.h>
#  include <ws2tcpip.h>
#  include <windows.h>
#  include <iphlpapi.h>
#endif

namespace PulseCore {
namespace {
using CounterPair = std::pair<std::uint64_t, std::uint64_t>;

#ifdef _WIN32
std::uint64_t FileTimeValue(FILETIME value) {
    return (static_cast<std::uint64_t>(value.dwHighDateTime) << 32) | value.dwLowDateTime;
}
#endif

std::optional<CpuCounters> ReadCpu() {
#ifdef _WIN32
    FILETIME idle{}, kernel{}, user{};
    if (GetSystemTimes(&idle, &kernel, &user)) {
        return CpuCounters{FileTimeValue(kernel) + FileTimeValue(user), FileTimeValue(idle)};
    }
#elif defined(__linux__)
    std::ifstream input("/proc/stat");
    std::string line;
    if (std::getline(input, line)) {
        std::istringstream numbers(line);
        std::string label;
        std::uint64_t user = 0, nice = 0, system = 0, idle = 0, wait = 0, irq = 0, softIrq = 0, steal = 0;
        if (numbers >> label >> user >> nice >> system >> idle && label == "cpu") {
            // Linux guest counters are already counted in user and nice.
            numbers >> wait >> irq >> softIrq >> steal;
            return CpuCounters{user + nice + system + idle + wait + irq + softIrq + steal, idle + wait};
        }
    }
#endif
    return std::nullopt;
}

std::optional<CounterPair> ReadMemory() {
#ifdef _WIN32
    MEMORYSTATUSEX memory{};
    memory.dwLength = sizeof(memory);
    if (GlobalMemoryStatusEx(&memory) && memory.ullAvailPhys <= memory.ullTotalPhys && memory.ullTotalPhys > 0) {
        return CounterPair{memory.ullTotalPhys, memory.ullAvailPhys};
    }
#elif defined(__linux__)
    std::ifstream input("/proc/meminfo");
    std::string line;
    std::uint64_t total = 0;
    std::optional<std::uint64_t> available;
    while (std::getline(input, line)) {
        if (line.rfind("MemTotal:", 0) != 0 && line.rfind("MemAvailable:", 0) != 0) continue;
        std::istringstream field(line);
        std::string label, unit;
        std::uint64_t value = 0;
        if (!(field >> label >> value >> unit) || unit != "kB") continue;
        if (label == "MemTotal:") total = value * 1024;
        else available = value * 1024;
        if (total > 0 && available && *available <= total) return CounterPair{total, *available};
    }
#endif
    return std::nullopt;
}

std::optional<CounterPair> ReadNetwork() {
    CounterPair counters{};
#ifdef _WIN32
    MIB_IF_TABLE2* interfaces = nullptr;
    if (GetIfTable2(&interfaces) != NO_ERROR || !interfaces) return std::nullopt;
    for (ULONG index = 0; index < interfaces->NumEntries; ++index) {
        const auto& row = interfaces->Table[index];
        if (row.Type == IF_TYPE_SOFTWARE_LOOPBACK) continue;
        counters.first += row.InOctets;
        counters.second += row.OutOctets;
    }
    FreeMibTable(interfaces);
#elif defined(__linux__)
    std::ifstream input("/proc/net/dev");
    if (!input) return std::nullopt;
    std::string line;
    while (std::getline(input, line)) {
        const auto separator = line.find(':');
        const auto name = line.find_first_not_of(" \t");
        if (separator == std::string::npos || name == std::string::npos || name >= separator) continue;
        if (std::string_view(line).substr(name, separator - name) == "lo") continue;
        std::istringstream fields(line.substr(separator + 1));
        std::uint64_t received = 0, sent = 0, unused = 0;
        fields >> received;
        for (int index = 0; index < 7; ++index) fields >> unused;
        if (!(fields >> sent)) return std::nullopt;
        counters.first += received;
        counters.second += sent;
    }
    if (!input.eof()) return std::nullopt;
#else
    return std::nullopt;
#endif
    return counters;
}
} // namespace

std::optional<double> CpuRatio(CpuCounters previous, CpuCounters current) {
    if (current.Total <= previous.Total || current.Idle < previous.Idle) return std::nullopt;
    const auto total = current.Total - previous.Total;
    const auto idle = current.Idle - previous.Idle;
    if (idle > total) return std::nullopt;
    return static_cast<double>(total - idle) / static_cast<double>(total);
}

HostTelemetryBatch HostTelemetry::Collect(const std::filesystem::path& diskPath, TelemetryTime now) {
    HostTelemetryBatch result;
    const auto emit = [&](const char* metric, MetricUnit unit, double value) {
        result.Samples.push_back({HostSource, metric, unit, value, now});
    };

    const auto cpu = ReadCpu();
    const auto ratio = cpu && previousCpu_ ? CpuRatio(*previousCpu_, *cpu) : std::nullopt;
    if (ratio) emit("cpu.utilization", MetricUnit::Ratio, *ratio);
    previousCpu_ = cpu;

    const auto memory = ReadMemory();
    if (memory) {
        emit("memory.capacity", MetricUnit::Bytes, static_cast<double>(memory->first));
        emit("memory.used", MetricUnit::Bytes, static_cast<double>(memory->first - memory->second));
    }

    std::error_code error;
    const auto disk = std::filesystem::space(diskPath, error);
    const bool hasDisk = !error && disk.capacity > 0 && disk.free <= disk.capacity;
    if (hasDisk) {
        emit("filesystem.capacity", MetricUnit::Bytes, static_cast<double>(disk.capacity));
        emit("filesystem.used", MetricUnit::Bytes, static_cast<double>(disk.capacity - disk.free));
    }

    const auto network = ReadNetwork();
    if (network) {
        emit("network.received", MetricUnit::Bytes, static_cast<double>(network->first));
        emit("network.sent", MetricUnit::Bytes, static_cast<double>(network->second));
    }
    result.Complete = ratio && memory && hasDisk && network;
    return result;
}

} // namespace PulseCore
