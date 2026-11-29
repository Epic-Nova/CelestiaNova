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

} // namespace

std::optional<MeshRegistrySnapshot> ParseMeshRegistrySnapshot(std::string_view body) {
    using Json = nlohmann::json;
    if (body.empty() || body.size() > MaxMeshRegistryResponseBytes) return std::nullopt;

    try {
        const auto document = Json::parse(body, [](int depth, Json::parse_event_t, Json&) {
            if (depth > 12) throw std::invalid_argument("Mesh registry response is too deeply nested.");
            return true;
        });
        const auto& entries = document.at("instances");
        if (!entries.is_array() || entries.size() > 256 || !document.at("policy").is_object()) return std::nullopt;

        MeshRegistrySnapshot snapshot;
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
    } catch (const Json::exception&) {
        return std::nullopt;
    } catch (const std::invalid_argument&) {
        return std::nullopt;
    }
}

} // namespace MeshCore
