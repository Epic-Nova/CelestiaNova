#include "Utils/ExtensionParameterDescription.h"

#include "json.hpp"

#include <algorithm>
#include <cmath>
#include <fstream>
#include <map>
#include <regex>
#include <set>
#include <stdexcept>

namespace {

using Json = nlohmann::json;
namespace fs = std::filesystem;

bool IsExtensionId(const std::string& id) {
    static const std::regex pattern("[a-z0-9][a-z0-9_.-]{0,127}");
    return std::regex_match(id, pattern);
}

bool IsMetadataDirectory(const fs::path& path) {
    static const std::set<fs::path> skipped{"Binaries", "Content", "Intermediate", "Install", "MenuDefinitions", "Source", "Tests"};
    return skipped.count(path.filename()) == 0;
}

std::map<std::string, Json> ReadDescriptors(const fs::path& extensionsDirectory) {
    std::map<std::string, Json> descriptors;

    for (auto entry = fs::recursive_directory_iterator(extensionsDirectory);
         entry != fs::recursive_directory_iterator(); ++entry) {
        if (entry->is_directory() && !IsMetadataDirectory(entry->path())) {
            entry.disable_recursion_pending();
            continue;
        }
        if (entry->is_symlink() || !entry->is_regular_file() || entry->path().extension() != ".json") {
            continue;
        }
        if (entry->file_size() > 1024 * 1024) {
            continue;
        }

        std::ifstream input(entry->path(), std::ios::binary);
        const auto descriptor = Json::parse(input, nullptr, false);
        if (!descriptor.is_object() || !descriptor.contains("file") || !descriptor["file"].is_string()
            || !descriptor.contains("id") || !descriptor["id"].is_string()) {
            continue;
        }

        const auto id = descriptor["id"].get<std::string>();
        if (!IsExtensionId(id)) {
            throw std::runtime_error("Invalid extension descriptor identifier.");
        }
        if (!descriptors.emplace(id, descriptor).second) {
            throw std::runtime_error("Duplicate extension descriptor: " + id);
        }
    }

    return descriptors;
}

void CheckAllowedProperties(const Json& object, const std::set<std::string>& allowed, const std::string& context) {
    if (!object.is_object()) {
        throw std::runtime_error("Invalid metadata in " + context + ".");
    }
    for (auto property = object.begin(); property != object.end(); ++property) {
        if (allowed.count(property.key()) == 0) {
            throw std::runtime_error("Unsupported metadata property in " + context + ".");
        }
    }
}

bool HasBoundedString(const Json& object, const char* key, std::size_t maximum) {
    const auto value = object.find(key);
    return value != object.end() && value->is_string()
        && !value->get_ref<const std::string&>().empty()
        && value->get_ref<const std::string&>().size() <= maximum;
}

bool IsKeyForgeReference(const std::string& value) {
    static const std::regex pattern("keyforge://[A-Za-z0-9][A-Za-z0-9._-]*(/[A-Za-z0-9][A-Za-z0-9._-]*)*");
    return value.size() <= 256 && std::regex_match(value, pattern);
}

bool IsParameterDefaultValid(const Json& value, const Json& field, const std::string& type) {
    if (field["secret"].get<bool>()) {
        const auto& injection = field["injection"];
        return value.is_string() && IsKeyForgeReference(value.get_ref<const std::string&>())
            && (!injection.contains("reference") || value == injection["reference"]);
    }
    if (type == "boolean") {
        return value.is_boolean();
    }
    if (type == "integer" || type == "number") {
        if (!value.is_number() || (type == "integer" && !value.is_number_integer())) {
            return false;
        }
        const auto number = value.get<double>();
        const auto exactIntegerLimit = 9007199254740991.0;
        return std::isfinite(number)
            && (type != "integer" || std::abs(number) <= exactIntegerLimit)
            && (!field.contains("minimum") || number >= field["minimum"].get<double>())
            && (!field.contains("maximum") || number <= field["maximum"].get<double>());
    }
    if (!value.is_string()) {
        return false;
    }
    const auto& text = value.get_ref<const std::string&>();
    if (text.empty() || text.size() > 4096 || std::any_of(text.begin(), text.end(), [](unsigned char byte) {
        return byte < 32 || byte == 127;
    })) {
        return false;
    }
    if (type == "enum") {
        const auto& choices = field["choices"];
        return std::find(choices.begin(), choices.end(), value) != choices.end();
    }
    if (type == "url") {
        static const std::regex pattern(R"(https?://([A-Za-z0-9.-]+|\[[0-9A-Fa-f:]+\])(:[0-9]{1,5})?([/?#][^[:space:]\\]*)?)");
        return std::regex_match(text, pattern);
    }

    return true;
}

void ValidateField(const Json& field, const std::string& context) {
    static const std::set<std::string> fields{
        "key", "label", "type", "description", "secret", "injection", "choices", "minimum", "maximum", "default"
    };
    static const std::set<std::string> types{"string", "integer", "number", "boolean", "enum", "url", "file"};
    static const std::regex keyPattern("[A-Za-z][A-Za-z0-9_.-]{0,127}");
    static const std::regex environmentName("[A-Z][A-Z0-9_]{0,127}");
    CheckAllowedProperties(field, fields, context);

    if (!HasBoundedString(field, "key", 128) || !HasBoundedString(field, "label", 128)
        || !HasBoundedString(field, "type", 16) || !HasBoundedString(field, "description", 512)
        || !field.contains("secret") || !field["secret"].is_boolean() || !field.contains("injection")
        || !std::regex_match(field["key"].get<std::string>(), keyPattern)) {
        throw std::runtime_error("Incomplete parameter declaration in " + context + ".");
    }

    const auto type = field["type"].get<std::string>();
    const auto& injection = field["injection"];
    CheckAllowedProperties(injection, {"kind", "target", "reference"}, context);
    if (types.count(type) == 0 || !HasBoundedString(injection, "kind", 24)
        || !HasBoundedString(injection, "target", 128)
        || !std::regex_match(injection["target"].get<std::string>(), environmentName)) {
        throw std::runtime_error("Invalid parameter type or injection in " + context + ".");
    }

    const auto kind = injection["kind"].get<std::string>();
    if (kind != (type == "file" ? "file-path" : "env-file")) {
        throw std::runtime_error("The parameter type and injection kind disagree in " + context + ".");
    }

    if (injection.contains("reference")) {
        if (!field["secret"].get<bool>() || !HasBoundedString(injection, "reference", 256)
            || !IsKeyForgeReference(injection["reference"].get_ref<const std::string&>())) {
            throw std::runtime_error("Invalid secret reference in " + context + ".");
        }
    }

    if (type == "enum") {
        if (!field.contains("choices") || !field["choices"].is_array() || field["choices"].empty()
            || field["choices"].size() > 30 || field["secret"].get<bool>()) {
            throw std::runtime_error("Invalid enumeration in " + context + ".");
        }
        std::set<std::string> distinct;
        for (const auto& choice : field["choices"]) {
            if (!choice.is_string() || choice.get_ref<const std::string&>().empty()
                || choice.get_ref<const std::string&>().size() > 128 || !distinct.insert(choice.get<std::string>()).second) {
                throw std::runtime_error("Invalid enumeration choice in " + context + ".");
            }
        }
    } else if (field.contains("choices")) {
        throw std::runtime_error("Choices require an enumeration in " + context + ".");
    }

    for (const auto* bound : {"minimum", "maximum"}) {
        if (field.contains(bound) && ((type == "integer" && !field[bound].is_number_integer())
            || (type == "number" && !field[bound].is_number()) || (type != "integer" && type != "number"))) {
            throw std::runtime_error("Invalid numeric limit in " + context + ".");
        }
    }
    if (field.contains("minimum") && field.contains("maximum") && field["minimum"] > field["maximum"]) {
        throw std::runtime_error("Reversed numeric limits in " + context + ".");
    }
    if (field.contains("default") && !IsParameterDefaultValid(field["default"], field, type)) {
        throw std::runtime_error("Invalid parameter default in " + context + ".");
    }
}

struct Parameter {
    Json metadata;
    bool required;
};

class ParameterResolver {
public:
    explicit ParameterResolver(const std::map<std::string, Json>& descriptors) : descriptors_(descriptors) {}

    Json Describe(const std::string& extensionId) {
        Resolve(extensionId);
        auto required = Json::array();
        auto optional = Json::array();
        for (const auto& [key, parameter] : parameters_) {
            (parameter.required ? required : optional).push_back(parameter.metadata);
        }
        return {{"extension_id", extensionId}, {"schema_version", 1}, {"required", required}, {"optional", optional}};
    }

private:
    void Resolve(const std::string& id) {
        if (resolved_.count(id) != 0) {
            return;
        }
        if (!visiting_.insert(id).second) {
            throw std::runtime_error("Parameter inheritance cycle for extension: " + id);
        }
        const auto descriptor = descriptors_.find(id);
        if (descriptor == descriptors_.end()) {
            throw std::runtime_error("Unknown extension descriptor: " + id);
        }

        const auto schema = descriptor->second.find("parameterSchema");
        if (schema != descriptor->second.end()) {
            ResolveSchema(id, *schema);
        }

        visiting_.erase(id);
        resolved_.insert(id);
    }

    void ResolveSchema(const std::string& id, const Json& schema) {
        CheckAllowedProperties(schema, {"schema_version", "parents", "required", "optional"}, id);
        if (!schema.contains("schema_version") || !schema["schema_version"].is_number_integer() || schema["schema_version"] != 1) {
            throw std::runtime_error("Unsupported parameter schema version for extension: " + id);
        }
        if (schema.contains("parents")) {
            const auto& parents = schema["parents"];
            if (!parents.is_array() || parents.size() > 16) {
                throw std::runtime_error("Invalid parameter parents for extension: " + id);
            }
            std::set<std::string> distinct;
            for (const auto& parent : parents) {
                if (!parent.is_string() || !IsExtensionId(parent.get<std::string>())
                    || !distinct.insert(parent.get<std::string>()).second) {
                    throw std::runtime_error("Invalid parameter parent for extension: " + id);
                }
                Resolve(parent.get<std::string>());
            }
        }
        ReadParameters(schema, "required", true, id);
        ReadParameters(schema, "optional", false, id);
    }

    void ReadParameters(const Json& schema, const char* group, bool required, const std::string& id) {
        const auto fields = schema.find(group);
        if (fields == schema.end()) {
            return;
        }
        if (!fields->is_array() || fields->size() > 128) {
            throw std::runtime_error("Invalid parameter list for extension: " + id);
        }
        for (const auto& field : *fields) {
            ValidateField(field, id);
            const auto key = field["key"].get<std::string>();
            const auto [existing, inserted] = parameters_.emplace(key, Parameter{field, required});
            if (!inserted && (existing->second.metadata != field || existing->second.required != required)) {
                auto original = existing->second.metadata;
                auto replacement = field;
                original.erase("default");
                replacement.erase("default");
                const auto& inherited = existing->second.metadata;
                if (existing->second.required != required || original != replacement
                    || (inherited.contains("default") && field.contains("default") && inherited["default"] != field["default"])) {
                    throw std::runtime_error("Conflicting parameter declaration for " + key + " in extension: " + id);
                }
                if (field.contains("default")) {
                    existing->second.metadata["default"] = field["default"];
                }
            }
            const auto target = field["injection"]["target"].get<std::string>();
            const auto [injection, unique] = injectionTargets_.emplace(target, key);
            if (!unique && injection->second != key) {
                throw std::runtime_error("Conflicting injection target in extension: " + id);
            }
        }
    }

    const std::map<std::string, Json>& descriptors_;
    std::map<std::string, Parameter> parameters_;
    std::map<std::string, std::string> injectionTargets_;
    std::set<std::string> visiting_;
    std::set<std::string> resolved_;
};

} // namespace

namespace Utils {

std::string DescribeExtensionParameters(const fs::path& extensionsDirectory, const std::string& extensionId) {
    if (!IsExtensionId(extensionId)) {
        throw std::runtime_error("Invalid extension identifier.");
    }

    const auto descriptors = ReadDescriptors(extensionsDirectory);
    return ParameterResolver(descriptors).Describe(extensionId).dump();
}

} // namespace Utils
