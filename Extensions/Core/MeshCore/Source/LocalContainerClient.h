#pragma once
#include <json.hpp>
#include <algorithm>
#include <string>
#include <vector>

namespace MeshCore::LocalContainer {
struct Target { std::string id, label, endpoint, audience; };
inline const std::vector<Target>& Targets() {
    static const std::vector<Target> values = {
        {"auth-api-local", "Auth API container", "http://127.0.0.1:9181", "celestianova.instance.auth-api-local"},
        {"novaverse-local", "Novaverse container", "http://127.0.0.1:9182", "celestianova.instance.novaverse-local"}};
    return values;
}
struct Identity { std::vector<std::string> capabilities, actions; };
inline bool ParseIdentity(const std::string& body, const Target& expected, Identity& output) {
    try {
        const auto value = nlohmann::json::parse(body);
        if (value.value("schema_version", 0) != 1 || value.value("service", "") != "celestianova-agent" ||
            value.value("instance_id", "") != expected.id || value.value("audience", "") != expected.audience ||
            !value.at("capabilities").is_array() || !value.at("allowed_actions").is_array()) return false;
        Identity result;
        const auto read = [](const nlohmann::json& values, std::vector<std::string>& destination) {
            if (values.size() > 32) return false;
            for (const auto& item : values) {
                if (!item.is_string()) return false;
                const auto text = item.get<std::string>();
                if (text.empty() || text.size() > 96 || !std::all_of(text.begin(), text.end(), [](unsigned char c) {
                    return (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '.' || c == '_' || c == '-'; })) return false;
                destination.push_back(text);
            }
            return true;
        };
        if (!read(value.at("capabilities"), result.capabilities) || value.at("allowed_actions").size() > 16) return false;
        for (const auto& action : value.at("allowed_actions")) {
            if (!action.is_object() || action.value("scope", "") != "celestia.remote.restart") return false;
            const auto id = action.value("id", "");
            if (id != "restart-php" && id != "restart-authentication-mail-worker") return false;
            result.actions.push_back(id);
        }
        output = std::move(result); return true;
    } catch (...) { return false; }
}
inline bool ParseStatus(const std::string& body, const Target& expected, std::string& summary, bool* actionPending = nullptr) {
    try {
        const auto value = nlohmann::json::parse(body);
        Identity verified;
        if (!ParseIdentity(body, expected, verified)) return false;
        if (actionPending) *actionPending = false;
        // Do not print arbitrary remote strings, process arguments or logs.
        summary = "Live status verified for " + expected.label + ".";
        if (value.contains("metrics") && value["metrics"].is_object()) {
            const auto& metrics = value["metrics"];
            if (metrics.contains("agent_uptime_seconds") && metrics["agent_uptime_seconds"].is_number_unsigned())
                summary += " Agent uptime: " + std::to_string(metrics["agent_uptime_seconds"].get<unsigned long long>()) + " seconds.";
            if (metrics.contains("agent_rss_kib") && metrics["agent_rss_kib"].is_number_unsigned())
                summary += " Memory: " + std::to_string(metrics["agent_rss_kib"].get<unsigned long long>()) + " KiB.";
        }
        if (value.contains("last_action") && value["last_action"].is_object()) {
            const auto actionState = value["last_action"].value("state", "");
            if (actionPending) *actionPending = actionState == "queued" || actionState == "running";
            for (const auto* allowed : {"queued", "running", "completed", "failed", "idle"})
                if (actionState == allowed) summary += " Last action: " + actionState + ".";
        }
        if (value.contains("processes") && value["processes"].is_array() && value["processes"].size() <= 16) {
            for (const auto& process : value["processes"]) {
                if (!process.is_object()) continue;
                const auto name = process.value("name", "");
                const auto state = process.value("state", "");
                if (name != "php" && name != "authentication-mail-worker") continue;
                for (const auto* allowed : {"RUNNING", "STARTING", "STOPPED", "STOPPING", "BACKOFF", "EXITED", "FATAL", "UNKNOWN"})
                    if (state == allowed) summary += " " + name + ": " + state + ".";
            }
        }
        return true;
    } catch (...) { return false; }
}
}
