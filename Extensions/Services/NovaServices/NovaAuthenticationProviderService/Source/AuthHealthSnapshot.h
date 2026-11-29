#pragma once

#include <array>
#include <chrono>
#include <cstdint>
#include <ctime>
#include <iomanip>
#include <optional>
#include <sstream>
#include <string>
#include <json.hpp>

namespace AuthenticationHealth {

using Clock = std::chrono::system_clock;
inline constexpr std::array<const char*, 11> ComponentKeys{
    "runtime", "auth_database", "restrictions_database", "application_database", "redis", "signing",
    "password_provider", "mail_transport", "mail_queue", "mail_worker", "supervisor"
};
inline constexpr int StaleAfterSeconds = 90;

inline bool IsLocalBase(const std::string& base) {
    for (const auto* authority : {"http://127.0.0.1", "http://localhost", "http://[::1]",
                                 "https://127.0.0.1", "https://localhost", "https://[::1]"}) {
        const std::string prefix(authority);
        if (base == prefix) return true;
        if (base.rfind(prefix + ":", 0) != 0) continue;
        const auto port = base.substr(prefix.size() + 1);
        if (port.empty() || port.size() > 5) return false;
        for (const auto character : port) if (character < '0' || character > '9') return false;
        const auto value = std::stoi(port);
        return value > 0 && value <= 65535;
    }
    return false;
}

inline std::string Timestamp(Clock::time_point time = Clock::now()) {
    const auto value = Clock::to_time_t(time);
    std::tm utc{};
#ifdef _WIN32
    gmtime_s(&utc, &value);
#else
    gmtime_r(&value, &utc);
#endif
    std::ostringstream output;
    output << std::put_time(&utc, "%Y-%m-%dT%H:%M:%SZ");
    return output.str();
}

inline std::optional<Clock::time_point> ParseTimestamp(const nlohmann::json& value) {
    if (!value.is_string()) return std::nullopt;
    const auto text = value.get<std::string>();
    if (text.size() < 20 || text.size() > 35) return std::nullopt;
    std::tm utc{};
    std::istringstream input(text.substr(0, 19));
    input >> std::get_time(&utc, "%Y-%m-%dT%H:%M:%S");
    if (input.fail()) return std::nullopt;
    auto suffix = text.substr(19);
    if (!suffix.empty() && suffix.front() == '.') {
        const auto last = suffix.find_first_not_of("0123456789", 1);
        if (last == 1 || last == std::string::npos) return std::nullopt;
        suffix = suffix.substr(last);
    }
    if (suffix != "Z" && suffix != "+00:00") return std::nullopt;
#ifdef _WIN32
    const auto seconds = _mkgmtime(&utc);
#else
    const auto seconds = timegm(&utc);
#endif
    if (seconds < 0) return std::nullopt;
    const auto parsed = Clock::from_time_t(seconds);
    if (Timestamp(parsed) != text.substr(0, 19) + "Z") return std::nullopt;
    return parsed;
}

inline std::string Status(const nlohmann::json& value) {
    if (value.is_string()) {
        const auto status = value.get<std::string>();
        if (status == "healthy" || status == "degraded" || status == "unhealthy" || status == "unknown") return status;
    }
    return "unknown";
}

inline std::string AggregatedComponentStatus(const std::string& key, const std::string& status) {
    static const std::array<const char*, 7> critical{
        "runtime", "auth_database", "restrictions_database", "application_database", "redis", "signing", "password_provider"
    };
    if (status == "unhealthy") {
        for (const auto* candidate : critical) if (key == candidate) return "unhealthy";
        return "degraded";
    }
    return status;
}

inline std::string MergeStatus(const std::string& current, const std::string& next) {
    const auto rank = [](const std::string& status) {
        return status == "unhealthy" ? 3 : status == "degraded" ? 2 : status == "unknown" ? 1 : 0;
    };
    return rank(next) > rank(current) ? next : current;
}

inline nlohmann::json Duration(const nlohmann::json& value) {
    if (value.is_number_integer()) {
        const auto duration = value.get<std::int64_t>();
        if (duration >= 0 && duration <= 60000) return duration;
    }
    return nullptr;
}

inline std::string Observation(const nlohmann::json& value) {
    static const std::array<const char*, 20> allowed{
        "probe_succeeded", "probe_failed", "not_configured", "configuration_only", "dependency_unavailable",
        "budget_exhausted", "smtp_authenticated", "smtp_probe_failed", "worker_heartbeat_fresh",
        "worker_heartbeat_missing", "worker_heartbeat_stale", "queue_ready", "queue_backlog", "queue_failed_jobs",
        "queue_unavailable", "supervisor_running", "supervisor_not_running", "supervisor_socket_missing",
        "supervisor_probe_failed", "not_measured"
    };
    if (value.is_string()) {
        const auto code = value.get<std::string>();
        for (const auto* candidate : allowed) if (code == candidate) return code;
    }
    return "not_measured";
}

inline nlohmann::json EmptySnapshot(const char* observation = "not_measured") {
    nlohmann::json components = nlohmann::json::object();
    for (const auto* key : ComponentKeys) {
        components[key] = {{"status", "unknown"}, {"measured_at", nullptr}, {"duration_ms", nullptr}, {"observation", observation}};
    }
    return {{"service", "auth-api"}, {"status", "unknown"}, {"measured_at", nullptr}, {"duration_ms", nullptr}, {"components", components}};
}

inline std::optional<nlohmann::json> Sanitize(const std::string& body, Clock::time_point now = Clock::now()) {
    if (body.empty() || body.size() > 65536) return std::nullopt;
    try {
        const auto input = nlohmann::json::parse(body);
        if (!input.is_object() || input.value("service", "") != "auth-api" || !input.contains("components") ||
            !input.at("components").is_object() || !ParseTimestamp(input.value("measured_at", nlohmann::json{}))) return std::nullopt;
        const auto measured = *ParseTimestamp(input.at("measured_at"));
        if (measured > now + std::chrono::seconds(5) || now - measured > std::chrono::seconds(StaleAfterSeconds)) return std::nullopt;
        auto snapshot = EmptySnapshot();
        snapshot["status"] = Status(input.value("status", nlohmann::json{}));
        snapshot["measured_at"] = input.at("measured_at");
        snapshot["duration_ms"] = Duration(input.value("duration_ms", nlohmann::json{}));
        for (const auto* key : ComponentKeys) {
            if (!input.at("components").contains(key) || !input.at("components").at(key).is_object()) continue;
            const auto& component = input.at("components").at(key);
            auto& safe = snapshot["components"][key];
            safe["status"] = Status(component.value("status", nlohmann::json{}));
            if (ParseTimestamp(component.value("measured_at", nlohmann::json{}))) safe["measured_at"] = component.at("measured_at");
            safe["duration_ms"] = Duration(component.value("duration_ms", nlohmann::json{}));
            safe["observation"] = Observation(component.value("observation", nlohmann::json{}));
            if (safe["status"] == "healthy" &&
                (safe["observation"] == "not_measured" || safe["observation"] == "configuration_only")) safe["status"] = "unknown";
        }
        return snapshot;
    } catch (...) {
        return std::nullopt;
    }
}

inline nlohmann::json WithFreshness(nlohmann::json snapshot, Clock::time_point now = Clock::now()) {
    auto aggregate = Status(snapshot.value("status", nlohmann::json{}));
    const auto assess = [now](nlohmann::json& item) {
        const auto measured = ParseTimestamp(item.value("measured_at", nlohmann::json{}));
        if (!measured) {
            item["status"] = "unknown";
            if (!item.contains("observation") || item.at("observation") == "probe_succeeded") item["observation"] = "not_measured";
        } else if (*measured > now + std::chrono::seconds(5)) {
            item["status"] = "unknown";
            item["observation"] = "invalid_timestamp";
        } else if (now - *measured > std::chrono::seconds(StaleAfterSeconds)) {
            item["status"] = "unknown";
            item["observation"] = "stale";
        }
    };
    for (const auto* key : ComponentKeys) {
        auto& component = snapshot["components"][key];
        assess(component);
        aggregate = MergeStatus(aggregate, AggregatedComponentStatus(key, component.at("status").get<std::string>()));
    }
    snapshot["status"] = aggregate;
    assess(snapshot);
    return snapshot;
}

} // namespace AuthenticationHealth
