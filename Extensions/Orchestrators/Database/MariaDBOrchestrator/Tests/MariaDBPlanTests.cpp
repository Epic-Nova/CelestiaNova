#include "MariaDBPlan.h"

#include <cstdlib>
#include <iostream>

namespace {

void Require(bool condition, const char* message) {
    if (!condition) {
        std::cerr << message << '\n';
        std::exit(1);
    }
}

} // namespace

int main() {
    MariaDB::Plan plan;
    plan.deploymentId = "local-test";
    plan.applicationUser = "service_user";
    plan.rootPasswordReference = "keyforge://mariadb/test-root";
    plan.applicationPasswordReference = "keyforge://mariadb/test-app";
    Require(MariaDB::Validate(plan).empty(), "Valid plan was rejected.");

    const auto compose = MariaDB::BuildCompose(plan);
    Require(compose.find("MARIADB_ROOT_HOST: \"localhost\"") != std::string::npos, "Root login must be local.");
    Require(compose.find("AUTH_DB_DATABASE: \"Auth\"") != std::string::npos, "Auth schema was omitted.");
    Require(compose.find("RESTRICTIONS_DB_DATABASE: \"Restrictions\"") != std::string::npos, "Restrictions schema was omitted.");
    Require(compose.find("keyforge://") == std::string::npos, "References must not enter Docker configuration.");
    Require(compose.find("ports:") == std::string::npos && compose.find("internal: true") != std::string::npos,
        "MariaDB must use a private network with no published ports.");

    auto invalid = plan;
    invalid.deploymentId = "../other";
    Require(!MariaDB::Validate(invalid).empty(), "Unsafe deployment path was accepted.");
    invalid = plan;
    invalid.applicationUser = "ROOT";
    Require(!MariaDB::Validate(invalid).empty(), "Root application principal was accepted.");
    invalid = plan;
    invalid.authSchema = "restrictions";
    Require(!MariaDB::Validate(invalid).empty(), "Case-insensitive duplicate schema was accepted.");
    invalid = plan;
    invalid.authSchema = "mysql";
    Require(!MariaDB::Validate(invalid).empty(), "System schema was accepted.");
    invalid = plan;
    invalid.authSchema = "bad\nname";
    Require(!MariaDB::Validate(invalid).empty(), "Unsafe database name was accepted.");
    invalid = plan;
    invalid.rootPasswordReference = "keyforge://mariadb/../other";
    Require(!MariaDB::Validate(invalid).empty(), "Unsafe credential reference was accepted.");
    invalid = plan;
    invalid.rootPasswordReference = invalid.applicationPasswordReference;
    Require(!MariaDB::Validate(invalid).empty(), "A shared root/application credential reference was accepted.");
}
