#include "MariaDBPlan.h"

#include <algorithm>
#include <array>
#include <sstream>

namespace MariaDB {
namespace {

bool IsLower(char value) {
    return value >= 'a' && value <= 'z';
}

bool IsDigit(char value) {
    return value >= '0' && value <= '9';
}

bool IsIdentifierCharacter(char value) {
    return IsLower(value) || (value >= 'A' && value <= 'Z') || IsDigit(value) || value == '_';
}

std::string Lowercase(std::string_view value) {
    std::string result(value);
    for (auto& character : result) {
        if (character >= 'A' && character <= 'Z') {
            character = static_cast<char>(character - 'A' + 'a');
        }
    }
    return result;
}

bool IsIdentifier(std::string_view value, std::size_t maxLength) {
    return !value.empty() && value.size() <= maxLength &&
        std::all_of(value.begin(), value.end(), IsIdentifierCharacter);
}

bool IsSecretReference(std::string_view value) {
    constexpr std::string_view prefix = "keyforge://";
    if (value.size() <= prefix.size() || value.size() > 256 || value.substr(0, prefix.size()) != prefix) {
        return false;
    }
    value.remove_prefix(prefix.size());
    for (;;) {
        const auto slash = value.find('/');
        const auto segment = value.substr(0, slash);
        if (segment.empty() || segment == "." || segment == ".." ||
            !std::all_of(segment.begin(), segment.end(), [](char character) {
                return IsIdentifierCharacter(character) || character == '-' || character == '.';
            })) {
            return false;
        }
        if (slash == std::string_view::npos) {
            return true;
        }
        value.remove_prefix(slash + 1);
    }
}

} // namespace

bool IsDeploymentId(std::string_view value) {
    return !value.empty() && value.size() <= 30 &&
        (IsLower(value.front()) || IsDigit(value.front())) &&
        std::all_of(value.begin(), value.end(), [](char character) {
            return IsLower(character) || IsDigit(character) || character == '-' || character == '_';
        });
}

std::string Validate(const Plan& plan) {
    if (!IsDeploymentId(plan.deploymentId)) {
        return "Deployment ID must contain 1 to 30 lowercase letters, digits, hyphens or underscores and start with a letter or digit.";
    }
    if (!IsIdentifier(plan.applicationUser, 32) || Lowercase(plan.applicationUser) == "root") {
        return "MARIADB_USER must identify a non-root account using 1 to 32 letters, digits or underscores.";
    }

    const std::array<std::string_view, 3> schemas = {plan.applicationSchema, plan.authSchema, plan.restrictionsSchema};
    constexpr std::array<std::string_view, 5> reserved = {"mysql", "information_schema", "performance_schema", "sys", "test"};
    for (const auto schema : schemas) {
        if (!IsIdentifier(schema, 64)) {
            return "Schema names must contain 1 to 64 letters, digits or underscores.";
        }
        const auto lower = Lowercase(schema);
        if (std::find(reserved.begin(), reserved.end(), lower) != reserved.end()) {
            return "Schema names must not refer to a MariaDB system or test schema.";
        }
    }
    if (Lowercase(plan.applicationSchema) == Lowercase(plan.authSchema) ||
        Lowercase(plan.applicationSchema) == Lowercase(plan.restrictionsSchema) ||
        Lowercase(plan.authSchema) == Lowercase(plan.restrictionsSchema)) {
        return "Application, Auth and Restrictions must use distinct schemas.";
    }
    if (!IsSecretReference(plan.rootPasswordReference) || !IsSecretReference(plan.applicationPasswordReference) ||
        plan.rootPasswordReference == plan.applicationPasswordReference) {
        return "MARIADB_ROOT_PASSWORD and MARIADB_PASSWORD must be distinct keyforge:// references.";
    }
    return {};
}

std::string BuildCompose(const Plan& plan) {
    std::ostringstream compose;
    compose << "services:\n"
        "  mariadb:\n"
        "    image: mariadb:11@sha256:c4124d1afa875e47f2892edf26b482fa54f796e2f342d3717a04ca091a22a9bd\n"
        "    restart: unless-stopped\n"
        "    entrypoint: [\"sh\", \"/opt/celestia-mariadb/runtime.sh\", \"start\"]\n"
        "    environment:\n"
        "      MARIADB_ROOT_HOST: \"localhost\"\n"
        "      MARIADB_USER: \"" << plan.applicationUser << "\"\n"
        "      MARIADB_DATABASE: \"" << plan.applicationSchema << "\"\n"
        "      AUTH_DB_DATABASE: \"" << plan.authSchema << "\"\n"
        "      RESTRICTIONS_DB_DATABASE: \"" << plan.restrictionsSchema << "\"\n"
        "    volumes:\n"
        "      - data:/var/lib/mysql\n"
        "      - type: bind\n"
        "        source: ./init.sh\n"
        "        target: /docker-entrypoint-initdb.d/10-celestia.sh\n"
        "        read_only: true\n"
        "        bind:\n"
        "          create_host_path: false\n"
        "      - type: bind\n"
        "        source: ./runtime.sh\n"
        "        target: /opt/celestia-mariadb/runtime.sh\n"
        "        read_only: true\n"
        "        bind:\n"
        "          create_host_path: false\n"
        "      - type: bind\n"
        "        source: ./secrets/.env\n"
        "        target: /run/secrets/celestia-mariadb.env\n"
        "        read_only: true\n"
        "        bind:\n"
        "          create_host_path: false\n"
        "    healthcheck:\n"
        "      test: [\"CMD\", \"sh\", \"/opt/celestia-mariadb/runtime.sh\", \"probe\"]\n"
        "      interval: 5s\n"
        "      timeout: 8s\n"
        "      retries: 8\n"
        "      start_period: 10s\n"
        "    networks: [data]\n"
        "networks:\n"
        "  data:\n"
        "    internal: true\n"
        "volumes:\n"
        "  data: {}\n";
    return compose.str();
}

} // namespace MariaDB
