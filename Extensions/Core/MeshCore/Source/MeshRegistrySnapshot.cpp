#include "MeshRegistrySnapshot.h"

#include <json.hpp>

#include <algorithm>
#include <ctime>
#include <iomanip>
#include <locale>
#include <set>
#include <sstream>
#include <stdexcept>
#include <utility>

namespace MeshCore {
namespace {

bool IsAlphanumeric(char byte) {
    return (byte >= 'a' && byte <= 'z') || (byte >= 'A' && byte <= 'Z') || (byte >= '0' && byte <= '9');
}

bool IsInstanceId(const std::string& value) {
    return !value.empty() && value.size() <= 128 && IsAlphanumeric(value.front()) &&
        std::all_of(value.begin(), value.end(), [](char byte) {
            return IsAlphanumeric(byte) || byte == '.' || byte == '_' || byte == ':' || byte == '-';
        });
}

std::optional<MeshRegistryClock::time_point> ParseExpiry(std::string_view value) {
    if (value.size() < 20 || value.size() > 35) return std::nullopt;
    auto suffix = value.substr(19);
    if (suffix.front() == '.') {
        const auto firstNonDigit = suffix.find_first_not_of("0123456789", 1);
        if (firstNonDigit <= 1 || firstNonDigit == std::string_view::npos) return std::nullopt;
        suffix.remove_prefix(firstNonDigit);
    }
    if (suffix != "Z" && suffix != "+00:00") return std::nullopt;

    std::tm utc{};
    const std::string datePart(value.substr(0, 19));
    std::istringstream input(datePart);
    input.imbue(std::locale::classic());
    if (!(input >> std::get_time(&utc, "%Y-%m-%dT%H:%M:%S"))) return std::nullopt;
    // Conversion normalizes invalid dates. Require the canonical date to round-trip.
#if defined(_WIN32)
    const auto epochSeconds = _mkgmtime(&utc);
#else
    const auto epochSeconds = timegm(&utc);
#endif
    const auto maximum = std::chrono::duration_cast<std::chrono::seconds>(
        MeshRegistryClock::time_point::max().time_since_epoch()).count();
    if (epochSeconds < 0 || epochSeconds > maximum) return std::nullopt;
    std::ostringstream output;
    output.imbue(std::locale::classic());
    output << std::put_time(&utc, "%Y-%m-%dT%H:%M:%S");
    if (output.str() != datePart) return std::nullopt;

    // Treat subsecond lease precision conservatively and never extend an expiry.
    return MeshRegistryClock::from_time_t(epochSeconds);
}

std::optional<MeshElection> ReadElection(const nlohmann::json& document) {
    const auto item = document.find("election");
    if (item == document.end() || !item->is_object()) return std::nullopt;
    const auto& term = item->at("term");
    const auto& candidate = item->at("candidate");
    const auto& primary = item->at("primary");
    const auto& expiry = item->at("expires_at");
    if (!term.is_number_unsigned() || term == 0) return std::nullopt;
    MeshElection result{term.get<std::uint64_t>(), {}, {}};
    if (!candidate.is_null()) {
        result.candidate = candidate.get<std::string>();
        if (!IsInstanceId(result.candidate)) return std::nullopt;
    }
    if (!primary.is_null()) {
        result.primary = primary.get<std::string>();
        if (result.primary.empty() || result.primary != result.candidate || !expiry.is_number_unsigned()) return std::nullopt;
        const auto maximum = std::chrono::duration_cast<std::chrono::seconds>(MeshRegistryClock::time_point::max().time_since_epoch()).count();
        const auto seconds = expiry.get<std::uint64_t>();
        if (seconds > static_cast<std::uint64_t>(maximum)) return std::nullopt;
        result.expiresAt = MeshRegistryClock::time_point(std::chrono::seconds(seconds));
    }
    return result;
}

nlohmann::json ParseRegistryJson(std::string_view body) {
    return nlohmann::json::parse(body, [](int depth, nlohmann::json::parse_event_t, nlohmann::json&) {
        if (depth > 12) throw std::invalid_argument("Mesh registry response is too deeply nested.");
        return true;
    });
}

} // namespace

std::optional<MeshElection> ParseMeshHeartbeatElection(std::string_view body) {
    if (body.empty() || body.size() > 16384) return std::nullopt;
    try {
        return ReadElection(ParseRegistryJson(body));
    } catch (const nlohmann::json::exception&) {
        return std::nullopt;
    } catch (const std::invalid_argument&) {
        return std::nullopt;
    }
}

std::optional<MeshRegistrySnapshot> ParseMeshRegistrySnapshot(std::string_view body) {
    if (body.empty() || body.size() > MaxMeshRegistryResponseBytes) return std::nullopt;

    try {
        const auto document = ParseRegistryJson(body);
        const auto& entries = document.at("instances");
        if (!entries.is_array() || entries.size() > 256 || !document.at("policy").is_object()) return std::nullopt;

        MeshRegistrySnapshot snapshot;
        snapshot.election = ReadElection(document);
        snapshot.leases.reserve(entries.size());
        std::set<std::string> ids;
        for (const auto& entry : entries) {
            auto id = entry.at("instance_id").get<std::string>();
            auto health = entry.at("health").get<std::string>();
            const auto expiry = ParseExpiry(entry.at("expires_at").get_ref<const std::string&>());
            if (!IsInstanceId(id) || !ids.insert(id).second || !expiry ||
                (health != "healthy" && health != "degraded" && health != "unhealthy")) return std::nullopt;
            snapshot.leases.push_back({std::move(id), std::move(health), *expiry});
        }
        std::sort(snapshot.leases.begin(), snapshot.leases.end(), [](const auto& left, const auto& right) {
            return left.instanceId < right.instanceId;
        });
        return snapshot;
    } catch (const nlohmann::json::exception&) {
        return std::nullopt;
    } catch (const std::invalid_argument&) {
        return std::nullopt;
    }
}

} // namespace MeshCore
