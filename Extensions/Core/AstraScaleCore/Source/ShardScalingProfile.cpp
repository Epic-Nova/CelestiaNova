#include "ShardScalingProfile.h"

#include "json.hpp"

#include <cmath>
#include <limits>
#include <set>

#ifndef _WIN32
#include <cerrno>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

namespace AstraScale {
namespace {

using Json = nlohmann::json;
constexpr std::uint64_t MaxMemoryBytes = std::uint64_t{1} << 50;
constexpr std::uint64_t MaxCpuMillicores = 1000000;
constexpr std::uint64_t NanocpusPerMillicore = 1000000;

struct InvalidJson {};

#ifndef _WIN32
class ProfileFile {
public:
    explicit ProfileFile(const char* path) : fd(open(path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK)) {}
    ~ProfileFile() {
        if (fd >= 0) {
            close(fd);
        }
    }
    ProfileFile(const ProfileFile&) = delete;
    ProfileFile& operator=(const ProfileFile&) = delete;

    const int fd;
};
#endif

Json ParseBoundedJson(std::string_view input, std::size_t maxBytes, int maxDepth) {
    if (input.empty() || input.size() > maxBytes) {
        return nullptr;
    }
    // Reject repeated keys so a profile validator and this decoder agree.
    std::vector<std::set<std::string>> keys(static_cast<std::size_t>(maxDepth + 1));
    try {
        const auto callback = [&](int depth, Json::parse_event_t event, Json& parsed) {
            if (depth > maxDepth) {
                throw InvalidJson{};
            }
            if (event == Json::parse_event_t::object_start) {
                keys[static_cast<std::size_t>(depth)].clear();
            }
            if (event == Json::parse_event_t::key &&
                !keys[static_cast<std::size_t>(depth - 1)].insert(parsed.get<std::string>()).second) {
                throw InvalidJson{};
            }
            return true;
        };
        return Json::parse(input.begin(), input.end(), callback, false);
    } catch (const InvalidJson&) {
        return nullptr;
    }
}

const Json& Field(const Json& object, const char* key) {
    static const Json missing;
    const auto field = object.find(key);
    return field == object.end() ? missing : *field;
}

bool IsString(const Json& field, std::string_view value) {
    return field.is_string() && field.get_ref<const std::string&>() == value;
}

bool ReadNumber(const Json& object, const char* key, std::uint64_t& value, std::uint64_t max) {
    const auto& field = Field(object, key);
    if (!field.is_number_unsigned()) {
        return false;
    }
    value = field.get<std::uint64_t>();
    return value <= max;
}

bool ReadOptionalNumber(const Json& object, const char* key, std::uint64_t& value, std::uint64_t max) {
    return !object.contains(key) || ReadNumber(object, key, value, max);
}

bool ReadRange(const Json& range, ResourceRange& result, std::uint64_t max) {
    return range.is_object() && ReadNumber(range, "minimum", result.minimum, max) &&
        ReadNumber(range, "maximum", result.maximum, max) && ReadNumber(range, "step", result.step, max);
}

bool IsAlphaNumeric(char character) {
    return (character >= 'a' && character <= 'z') || (character >= 'A' && character <= 'Z') ||
           (character >= '0' && character <= '9');
}

} // namespace

bool IsShardId(std::string_view value) {
    return !value.empty() && value.size() <= 255 && IsAlphaNumeric(value.front()) &&
        std::all_of(value.begin(), value.end(), [](char character) {
            return IsAlphaNumeric(character) || character == '.' || character == '_' ||
                character == ':' || character == '-';
        });
}

bool IsContainerId(std::string_view value) {
    constexpr std::size_t DockerIdLength = 64;
    return value.size() == DockerIdLength && value.find_first_not_of("0123456789abcdef") == value.npos;
}

std::optional<VerticalScalingPolicy> DecodeShardScalingProfile(
    std::string_view profileJson, std::string_view expectedShard) {
    if (!IsShardId(expectedShard)) {
        return std::nullopt;
    }
    const auto document = ParseBoundedJson(profileJson, MaximumProfileBytes, 6);
    const auto& scaling = Field(document, "scaling");
    if (!IsString(Field(document, "shard_id"), expectedShard) || !scaling.is_object()) {
        return std::nullopt;
    }

    VerticalScalingPolicy policy;
    const auto& enabled = Field(scaling, "enabled");
    const auto horizontalFields = scaling.count("min_replicas") + scaling.count("max_replicas") + scaling.count("horizontal");
    if (scaling.size() == horizontalFields || (enabled.is_boolean() && !enabled.get<bool>())) {
        return policy;
    }
    if (!enabled.is_boolean()) {
        return std::nullopt;
    }
    policy.enabled = true;
    auto up = static_cast<std::uint64_t>(policy.scaleUpPercent);
    auto down = static_cast<std::uint64_t>(policy.scaleDownPercent);
    auto count = static_cast<std::uint64_t>(policy.consecutiveSamples);
    auto age = static_cast<std::uint64_t>(policy.maxSampleAge.count());
    auto cooldown = static_cast<std::uint64_t>(policy.cooldown.count());
    if (!ReadRange(Field(scaling, "cpu_millicores"), policy.cpuMillicores, MaxCpuMillicores) ||
        !ReadRange(Field(scaling, "memory_bytes"), policy.memoryBytes, MaxMemoryBytes) ||
        !ReadOptionalNumber(scaling, "scale_up_percent", up, 100) ||
        !ReadOptionalNumber(scaling, "scale_down_percent", down, 100) ||
        !ReadOptionalNumber(scaling, "consecutive_samples", count, MaximumSampleCount) ||
        !ReadOptionalNumber(scaling, "max_sample_age_seconds", age,
            std::chrono::duration_cast<std::chrono::seconds>(MaximumSampleAge).count()) ||
        !ReadOptionalNumber(scaling, "cooldown_seconds", cooldown,
            std::chrono::duration_cast<std::chrono::seconds>(MaximumCooldown).count())) {
        return std::nullopt;
    }
    policy.scaleUpPercent = static_cast<unsigned>(up);
    policy.scaleDownPercent = static_cast<unsigned>(down);
    policy.consecutiveSamples = static_cast<std::size_t>(count);
    policy.maxSampleAge = std::chrono::seconds{static_cast<std::int64_t>(age)};
    policy.cooldown = std::chrono::seconds{static_cast<std::int64_t>(cooldown)};
    return IsValidVerticalScalingPolicy(policy) ? std::optional<VerticalScalingPolicy>{policy} : std::nullopt;
}

std::optional<VerticalScalingPolicy> ReadLocalShardScalingProfile(const char* path, std::string_view expectedShard) {
#ifdef _WIN32
    (void)path;
    (void)expectedShard;
    return std::nullopt;
#else
    if (!path || *path != '/' || !IsShardId(expectedShard)) {
        return std::nullopt;
    }
    const ProfileFile file(path);
    struct stat attributes {};
    if (file.fd < 0 || fstat(file.fd, &attributes) != 0 || !S_ISREG(attributes.st_mode) ||
        (attributes.st_uid != geteuid() && attributes.st_uid != 0) ||
        (attributes.st_mode & 0022) != 0 || attributes.st_size <= 0 ||
        static_cast<std::uintmax_t>(attributes.st_size) > MaximumProfileBytes) {
        return std::nullopt;
    }
    std::string document(static_cast<std::size_t>(attributes.st_size), '\0');
    std::size_t offset = 0;
    while (offset < document.size()) {
        const auto received = read(file.fd, document.data() + offset, document.size() - offset);
        if (received < 0 && errno == EINTR) {
            continue;
        }
        if (received <= 0) {
            return std::nullopt;
        }
        offset += static_cast<std::size_t>(received);
    }
    char extra = '\0';
    ssize_t trailing;
    do {
        trailing = read(file.fd, &extra, 1);
    } while (trailing < 0 && errno == EINTR);
    if (trailing != 0 || document.find('\0') != std::string::npos) {
        return std::nullopt;
    }
    return DecodeShardScalingProfile(document, expectedShard);
#endif
}

std::optional<ObservedContainer> DecodeContainerObservation(
    std::string_view inspectJson, std::string_view expectedId, std::string_view expectedShard) {
    const auto container = ParseBoundedJson(inspectJson, MaximumProfileBytes, 3);
    const auto& running = Field(container, "running");
    const auto& startedAt = Field(container, "started_at");
    std::uint64_t nanoCpus = 0;
    std::uint64_t cpuQuota = 0;
    std::uint64_t cpuPeriod = 0;
    ObservedContainer observation;
    if (!IsContainerId(expectedId) || !IsShardId(expectedShard) ||
        !IsString(Field(container, "id"), expectedId) || !IsString(Field(container, "shard_id"), expectedShard) ||
        !running.is_boolean() || !running.get<bool>() || !startedAt.is_string() ||
        !ReadNumber(container, "nano_cpus", nanoCpus, MaxCpuMillicores * NanocpusPerMillicore) ||
        nanoCpus < NanocpusPerMillicore || nanoCpus % NanocpusPerMillicore != 0 ||
        !ReadNumber(container, "cpu_quota", cpuQuota, 0) || !ReadNumber(container, "cpu_period", cpuPeriod, 0) ||
        !IsString(Field(container, "cpuset_cpus"), "") ||
        !ReadNumber(container, "memory", observation.limits.memoryBytes, MaxMemoryBytes) ||
        observation.limits.memoryBytes == 0) {
        return std::nullopt;
    }
    observation.limits.cpuMillicores = nanoCpus / NanocpusPerMillicore;
    observation.startedAt = startedAt.get<std::string>();
    if (observation.startedAt.empty() || observation.startedAt.size() > 80) {
        return std::nullopt;
    }
    return observation;
}

std::optional<WorkloadResources> DecodeContainerUsage(
    std::string_view statsJson, std::string_view expectedId, WorkloadResources limits) {
    const auto stats = ParseBoundedJson(statsJson, MaximumStatsBytes, 10);
    const auto& cpu = Field(stats, "cpu_stats");
    const auto& previousCpu = Field(stats, "precpu_stats");
    const auto& memory = Field(stats, "memory_stats");
    constexpr auto MaxCounter = std::numeric_limits<std::uint64_t>::max();
    std::uint64_t onlineCpus = 0;
    std::uint64_t usage = 0;
    std::uint64_t previousUsage = 0;
    std::uint64_t systemUsage = 0;
    std::uint64_t previousSystemUsage = 0;
    std::uint64_t memoryLimit = 0;
    WorkloadResources observation;
    if (!IsContainerId(expectedId) || !IsString(Field(stats, "id"), expectedId) ||
        !ReadNumber(cpu, "online_cpus", onlineCpus, 4096) || onlineCpus == 0 ||
        !ReadNumber(Field(cpu, "cpu_usage"), "total_usage", usage, MaxCounter) ||
        !ReadNumber(Field(previousCpu, "cpu_usage"), "total_usage", previousUsage, MaxCounter) ||
        !ReadNumber(cpu, "system_cpu_usage", systemUsage, MaxCounter) ||
        !ReadNumber(previousCpu, "system_cpu_usage", previousSystemUsage, MaxCounter) ||
        !ReadNumber(memory, "limit", memoryLimit, MaxMemoryBytes) || memoryLimit != limits.memoryBytes ||
        !ReadNumber(memory, "usage", observation.memoryBytes, MaxMemoryBytes) ||
        observation.memoryBytes == 0 || usage < previousUsage || previousSystemUsage == 0 ||
        systemUsage <= previousSystemUsage || usage - previousUsage > systemUsage - previousSystemUsage) {
        return std::nullopt;
    }
    const auto cpuMillicores = std::ceil(
        static_cast<long double>(usage - previousUsage) * static_cast<long double>(onlineCpus) * 1000.0L /
        static_cast<long double>(systemUsage - previousSystemUsage));
    observation.cpuMillicores = static_cast<std::uint64_t>(cpuMillicores);
    return observation;
}

const char* OutcomeName(VerticalScalingOutcome outcome) {
    switch (outcome) {
        case VerticalScalingOutcome::Disabled: return "disabled";
        case VerticalScalingOutcome::InvalidPolicy: return "invalid-policy";
        case VerticalScalingOutcome::InvalidCurrentLimits: return "limits-outside-policy";
        case VerticalScalingOutcome::Cooldown: return "cooldown";
        case VerticalScalingOutcome::InsufficientFreshSamples: return "insufficient-fresh-samples";
        case VerticalScalingOutcome::Hold: return "hold";
        case VerticalScalingOutcome::AtLimit: return "at-limit";
        case VerticalScalingOutcome::Increase: return "increase";
        case VerticalScalingOutcome::Decrease: return "decrease";
    }
    return "unknown";
}

} // namespace AstraScale
