#include "StorageProtocol.h"

#include <algorithm>
#include <array>
#include <initializer_list>
#include <set>
#include <utility>

namespace NovaStorage {
namespace {

bool AlphaNumeric(char character) {
    return (character >= 'a' && character <= 'z') || (character >= 'A' && character <= 'Z') ||
        (character >= '0' && character <= '9');
}

bool Name(std::string_view text, std::size_t maximum, bool colon) {
    return !text.empty() && text.size() <= maximum && AlphaNumeric(text.front()) &&
        std::all_of(text.begin(), text.end(), [colon](char character) {
            return AlphaNumeric(character) || character == '-' || character == '_' ||
                character == '.' || (colon && character == ':');
        });
}

std::string String(const Json& value, const char* key) {
    if (!value.at(key).is_string()) throw Fault(400, "invalid_request");
    return value.at(key).get<std::string>();
}

std::int64_t Integer(const Json& value, const char* key, std::int64_t minimum) {
    const auto& field = value.at(key);
    if (!field.is_number_integer() || (field.is_number_unsigned() &&
        field.get<std::uint64_t>() > static_cast<std::uint64_t>(MaximumInteger))) {
        throw Fault(400, "invalid_request");
    }
    const auto number = field.get<std::int64_t>();
    if (number < minimum || number > MaximumInteger) throw Fault(400, "invalid_request");
    return number;
}

Target ValidateTarget(const Json& value, std::initializer_list<const char*> fields) {
    if (!value.is_object() || value.size() != fields.size() + 4 ||
        !value.contains("schema_version") || !value.contains("shard_id") ||
        !value.contains("application_id") || !value.contains("account_id") ||
        !std::all_of(fields.begin(), fields.end(), [&value](const char* key) { return value.contains(key); })) {
        throw Fault(400, "invalid_request");
    }
    if (Integer(value, "schema_version", 1) != ApplicationSchemaVersion) throw Fault(400, "unsupported_schema");
    Target result{String(value, "shard_id"), String(value, "application_id"), String(value, "account_id")};
    if (!Name(result.shard, 255, true) || !IsApplicationId(result.application) || !IsApplicationId(result.account)) {
        throw Fault(400, "invalid_request");
    }
    return result;
}

ObjectRequest Object(const Json& value, Target target) {
    auto key = String(value, "object_key");
    if (!Name(key, 128, false)) throw Fault(400, "invalid_request");
    return {std::move(target), std::move(key)};
}

} // namespace

Fault::Fault(int code, const char* message) : std::runtime_error(message), status(code) {}

Json ParseJson(std::string_view text, std::size_t limit) {
    if (text.empty()) throw Fault(400, "invalid_json");
    if (text.size() > limit) throw Fault(413, "request_too_large");
    constexpr int depthLimit = 16;
    std::array<std::set<std::string>, depthLimit + 1> keys;
    const auto bounded = [&keys, depthLimit](int depth, Json::parse_event_t event, Json& value) {
        if (depth < 0 || depth > depthLimit) throw Fault(400, "invalid_json");
        const auto index = static_cast<std::size_t>(depth);
        if (event == Json::parse_event_t::object_start) keys[index].clear();
        if (event == Json::parse_event_t::key &&
            (index == 0 || !keys[index - 1].insert(value.get<std::string>()).second)) {
            throw Fault(400, "invalid_json");
        }
        return true;
    };
    auto value = Json::parse(text.begin(), text.end(), bounded, false);
    if (value.is_discarded()) throw Fault(400, "invalid_json");
    return value;
}

ObjectRequest ParseRead(const Json& request) {
    return Object(request, ValidateTarget(request, {"object_key"}));
}

WriteRequest ParseWrite(const Json& request) {
    auto path = Object(request, ValidateTarget(request, {"object_key", "expected_revision", "value"}));
    if (request.at("value").dump().size() > MaximumValueBytes) throw Fault(413, "object_too_large");
    return {std::move(path), Integer(request, "expected_revision", 0), request.at("value")};
}

GrantRequest ParseGrant(const Json& request) {
    auto target = ValidateTarget(request, {"grant_id", "item_id", "quantity"});
    auto grant = String(request, "grant_id");
    auto item = String(request, "item_id");
    if (!Name(grant, 128, true) || !IsItemId(item)) throw Fault(400, "invalid_request");
    return {std::move(target), std::move(grant), std::move(item), Integer(request, "quantity", 1)};
}

Json Envelope(Json data) {
    return {{"schema_version", ApplicationSchemaVersion}, {"data", std::move(data)}};
}

bool IsBase64Url(std::string_view text) {
    return !text.empty() && std::all_of(text.begin(), text.end(), [](char character) {
        return AlphaNumeric(character) || character == '-' || character == '_';
    });
}

bool IsApplicationId(std::string_view text) {
    if (text.size() != 36) return false;
    for (std::size_t index = 0; index < text.size(); ++index) {
        const auto character = text[index];
        if (index == 8 || index == 13 || index == 18 || index == 23) {
            if (character != '-') return false;
        } else if (!((character >= '0' && character <= '9') || (character >= 'a' && character <= 'f'))) {
            return false;
        }
    }
    return true;
}

bool IsItemId(std::string_view text) { return Name(text, 128, true); }

bool IsBearer(std::string_view text) {
    if (text.size() > 8192) return false;
    const auto first = text.find('.');
    if (first == std::string_view::npos) return false;
    const auto second = text.find('.', first + 1);
    if (second == std::string_view::npos) return false;
    return IsBase64Url(text.substr(0, first)) && IsBase64Url(text.substr(first + 1, second - first - 1)) &&
        IsBase64Url(text.substr(second + 1));
}

} // namespace NovaStorage
