#pragma once

#include <string>
#include <string_view>

namespace MariaDB {

struct Plan {
    std::string deploymentId;
    std::string applicationUser;
    std::string applicationSchema = "application";
    std::string authSchema = "Auth";
    std::string restrictionsSchema = "Restrictions";
    std::string rootPasswordReference;
    std::string applicationPasswordReference;
};

bool IsDeploymentId(std::string_view value);
std::string Validate(const Plan& plan);
std::string BuildCompose(const Plan& plan);

} // namespace MariaDB
