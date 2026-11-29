#include "GatewayProtocol.h"

#include <algorithm>
#include <array>
#include <cmath>

namespace Gateway {
namespace {

Json IntegerSchema(std::int64_t minimum) {
    return {{"type", "integer"}, {"minimum", minimum}, {"maximum", MaxSafeInteger}};
}

Json ObjectSchema(Json properties) {
    Json required = Json::array();
    for (auto item = properties.begin(); item != properties.end(); ++item) {
        required.push_back(item.key());
    }
    return {{"type", "object"}, {"properties", std::move(properties)}, {"required", std::move(required)},
            {"additionalProperties", false}};
}

bool IsAsciiAlnum(char value) {
    return (value >= '0' && value <= '9') || (value >= 'A' && value <= 'Z') || (value >= 'a' && value <= 'z');
}

bool IsInteger(const Json& value, std::int64_t minimum = -MaxSafeInteger) {
    if (!value.is_number()) return false;
    const double number = value.get<double>();
    return number >= static_cast<double>(minimum) && number <= static_cast<double>(MaxSafeInteger) &&
           std::trunc(number) == number;
}

const Json& EnvelopeFields() {
    static const Json fields = {
        {"version", {{"const", Version}}},
        {"schema_version", {{"const", SchemaVersion}}},
        {"operation", {{"type", "string"}, {"minLength", 1}, {"maxLength", 64}}},
        {"shard_id", {{"type", "string"}, {"maxLength", 255}, {"pattern", "^[A-Za-z0-9][A-Za-z0-9._:-]*(?![\\s\\S])"}}},
    };
    return fields;
}

const Json& EnvelopeSchema() {
    static const Json schema = [] {
        Json fields = EnvelopeFields();
        fields["input"] = {{"type", "object"}};
        return ObjectSchema(std::move(fields));
    }();
    return schema;
}

struct Operation {
    std::string_view name;
    std::string_view surface;
    std::string_view capability;
    Json input;
    Json output;
    Json (*run)(StateStore&, std::string_view, const Json&);
};

const std::array<Operation, 2>& Operations() {
    static const Json emptyRecord = ObjectSchema({
        {"revision", {{"const", 0}}},
        {"configuration", {{"type", "null"}}},
    });
    static const std::array<Operation, 2> operations = {{
        {"workload.config.get", "query", "gateway.config.read", ObjectSchema(Json::object()),
         Json{{"oneOf", Json::array({emptyRecord, StateSchema()})}},
         [](StateStore& state, std::string_view shard, const Json&) { return state.Get(shard); }},
        {"workload.config.set", "command", "gateway.config.write",
         ObjectSchema({{"expected_revision", IntegerSchema(0)}, {"configuration", ConfigurationSchema()}}),
         Json{{"oneOf", Json::array({StateSchema()})}},
         [](StateStore& state, std::string_view shard, const Json& input) {
             return state.Set(shard, input.at("expected_revision").get<std::int64_t>(), input.at("configuration"));
         }},
    }};
    return operations;
}

Json Versioned() {
    return {{"version", Version}, {"schema_version", SchemaVersion}};
}

} // namespace

Fault::Fault(int status, const char* code, const char* message, Json details)
    : std::runtime_error(message), status(status), code(code), details(std::move(details)) {}

Json ErrorBody(const Fault& fault) {
    Json error = {{"code", fault.code}, {"message", fault.what()}};
    if (!fault.details.is_null()) error["details"] = fault.details;
    Json result = Versioned();
    result["error"] = std::move(error);
    return result;
}

bool IsShardIdentifier(std::string_view value) {
    return !value.empty() && value.size() <= 255 && IsAsciiAlnum(value.front()) &&
           std::all_of(value.begin(), value.end(), [](char character) {
               return IsAsciiAlnum(character) || character == '.' || character == '_' ||
                      character == ':' || character == '-';
           });
}

bool IsBase64Url(std::string_view value) {
    return !value.empty() && std::all_of(value.begin(), value.end(), [](char character) {
        return IsAsciiAlnum(character) || character == '_' || character == '-';
    });
}

const Json& ConfigurationSchema() {
    static const Json schema = ObjectSchema({{"cpu_millicores", IntegerSchema(1)}, {"memory_bytes", IntegerSchema(1)}});
    return schema;
}

const Json& StateSchema() {
    static const Json schema = ObjectSchema({{"revision", IntegerSchema(1)}, {"configuration", ConfigurationSchema()}});
    return schema;
}

bool Conforms(const Json& value, const Json& schema) {
    if (schema.contains("const")) return value == schema.at("const");
    if (schema.contains("oneOf")) {
        const auto& options = schema.at("oneOf");
        return std::count_if(options.begin(), options.end(), [&](const Json& option) {
            return Conforms(value, option);
        }) == 1;
    }

    const auto& type = schema.at("type");
    if (type == "object") {
        if (!value.is_object()) return false;
        if (!schema.contains("properties")) return true;
        const auto& properties = schema.at("properties");
        if (value.size() != properties.size()) return false;
        for (auto property = properties.begin(); property != properties.end(); ++property) {
            if (!value.contains(property.key()) || !Conforms(value.at(property.key()), property.value())) return false;
        }
        return true;
    }
    if (type == "string") {
        if (!value.is_string()) return false;
        const auto& string = value.get_ref<const std::string&>();
        return string.size() >= schema.value("minLength", std::size_t{0}) &&
               string.size() <= schema.value("maxLength", std::size_t{255}) &&
               (!schema.contains("pattern") || IsShardIdentifier(string));
    }
    if (type == "integer") return IsInteger(value, schema.at("minimum").get<std::int64_t>());
    return type == "null" && value.is_null();
}

const Json& MappingRegistry() {
    static const Json result = [] {
        constexpr auto schemaUri = "https://json-schema.org/draft/2020-12/schema";
        Json catalog = Versioned();
        catalog["operations"] = Json::array();
        for (const auto& operation : Operations()) {
            Json fields = EnvelopeFields();
            fields["operation"] = {{"const", operation.name}};
            Json request = fields;
            request["input"] = operation.input;
            Json response = fields;
            response["data"] = operation.output;
            Json requestSchema = ObjectSchema(std::move(request));
            requestSchema["$schema"] = schemaUri;
            Json responseSchema = ObjectSchema(std::move(response));
            responseSchema["$schema"] = schemaUri;
            catalog["operations"].push_back({
                {"operation", operation.name}, {"kind", operation.surface}, {"capability", operation.capability},
                {"path", "/gateway/v1/" + std::string(operation.surface)}, {"request_schema", std::move(requestSchema)},
                {"response_schema", std::move(responseSchema)},
            });
        }
        return catalog;
    }();
    return result;
}

Json ExecuteCall(std::string_view surface, const Json& envelope, std::string_view bearer,
                 const WorkloadVerifier& verify, StateStore& state) {
    if (envelope.is_object()) {
        const auto unsupported = [&](const char* field, int supported) {
            return envelope.contains(field) && IsInteger(envelope.at(field)) && envelope.at(field) != supported;
        };
        if (unsupported("version", Version) || unsupported("schema_version", SchemaVersion)) {
            throw Fault(400, "unsupported_version", "The request must use the supported API and schema versions.");
        }
    }
    if (!Conforms(envelope, EnvelopeSchema())) {
        throw Fault(400, "invalid_request", "The request does not match the operation schema.");
    }

    const auto& operation = envelope.at("operation").get_ref<const std::string&>();
    const auto& shard = envelope.at("shard_id").get_ref<const std::string&>();
    const auto& input = envelope.at("input");
    const auto& operations = Operations();
    const auto entry = std::find_if(operations.begin(), operations.end(), [&](const auto& candidate) {
        return candidate.name == operation;
    });
    if (entry == operations.end()) throw Fault(404, "unknown_operation", "The operation does not exist.");
    if (entry->surface != surface) throw Fault(400, "wrong_operation_kind", "Use the endpoint declared in the operation mapping.");
    if (!Conforms(input, entry->input)) throw Fault(400, "invalid_request", "The request does not match the operation schema.");

    bool allowed = false;
    try {
        allowed = verify(bearer, shard, entry->capability);
    } catch (...) {
        throw Fault(503, "authority_unavailable", "Workload authorization is unavailable.");
    }
    if (!allowed) throw Fault(403, "forbidden", "The workload is not authorized for this Shard and operation.");

    Json output = Versioned();
    output["operation"] = operation;
    output["shard_id"] = shard;
    try {
        output["data"] = entry->run(state, shard, input);
    } catch (const Fault&) {
        throw;
    } catch (...) {
        throw Fault(503, "state_unavailable", "Workload configuration state is unavailable.");
    }
    return output;
}

} // namespace Gateway
