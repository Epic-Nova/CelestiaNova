#pragma once

#include <optional>
#include <string>
#include <vector>

namespace RabbitMQ {

struct Principal {
    std::string user;
    std::string passwordReference;
};

struct PrivateRoute {
    std::string shard;
    std::string queue;
    std::string routingKey;
    Principal principal;
};

struct Plan {
    std::string deployment;
    std::string vhost = "celestia";
    Principal publicPrincipal;
    std::optional<PrivateRoute> privateRoute;
    std::vector<std::string> publicShards;
};

bool IsDeploymentId(const std::string& value);
bool NormalizePlan(Plan& plan, std::string& error);
std::string BuildDefinitionsTemplate(const Plan& plan);
std::string BuildCompose(const Plan& plan);

} // namespace RabbitMQ
