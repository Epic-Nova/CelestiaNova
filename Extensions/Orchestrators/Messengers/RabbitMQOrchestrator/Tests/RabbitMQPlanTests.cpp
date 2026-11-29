#include "RabbitMQPlan.h"

#include <cstdlib>
#include <iostream>
#include <string>

namespace {
void Require(bool condition, const char* message) {
    if (condition) return;
    std::cerr << message << '\n';
    std::exit(1);
}
}

int main() {
    const RabbitMQ::Plan base{"demo", "celestia", {"public", "keyforge://rabbitmq/public-password"}, {}};
    std::string error;
    auto plan = base;
    Require(RabbitMQ::NormalizePlan(plan, error), "Public plan should validate.");
    auto definitions = RabbitMQ::BuildDefinitionsTemplate(plan);
    Require(definitions.find("celestia.public") != std::string::npos, "Public exchange must be rendered.");
    Require(definitions.find("celestia.private") == std::string::npos, "Private topology needs a Shard.");
    Require(definitions.find("keyforge://") == std::string::npos, "Broker definitions must not contain credential references.");
    const auto compose = RabbitMQ::BuildCompose(plan);
    Require(compose.find("name: celestia-rabbitmq-demo") == 0, "Deployment ID must scope the Docker project.");
    Require(compose.find("internal: true") != std::string::npos && compose.find("ports:") == std::string::npos,
        "Broker must stay on its isolated network.");

    plan.publicShards = {"infra.auth-api", "infra.reporting"};
    Require(RabbitMQ::NormalizePlan(plan, error), "Dotted public Shard identifiers should validate.");
    definitions = RabbitMQ::BuildDefinitionsTemplate(plan);
    Require(definitions.find(R"("destination":"celestia.public.infra.auth-api","destination_type":"queue","routing_key":"celestia.public.infra.auth-api")") != std::string::npos
        && definitions.find(R"("destination":"celestia.public.infra.reporting","destination_type":"queue","routing_key":"celestia.public.infra.reporting")") != std::string::npos,
        "Public Shards must get distinct, exact inbox bindings.");
    auto invalidRecipients = plan;
    invalidRecipients.publicShards = {"infra.auth-api", "infra.auth-api"};
    Require(!RabbitMQ::NormalizePlan(invalidRecipients, error), "Duplicate public Shard recipients must be rejected.");
    invalidRecipients.publicShards = {"infra.*"};
    Require(!RabbitMQ::NormalizePlan(invalidRecipients, error), "Wildcard public Shard recipients must be rejected.");

    plan.privateRoute = RabbitMQ::PrivateRoute{"app.demo", "", "", {"private", "keyforge://rabbitmq/private-password"}};
    Require(RabbitMQ::NormalizePlan(plan, error), "Private route should inherit its Shard namespace.");
    Require(plan.privateRoute->queue == "celestia.private.app.demo" &&
        plan.privateRoute->routingKey == plan.privateRoute->queue, "Private route defaults must match.");
    definitions = RabbitMQ::BuildDefinitionsTemplate(plan);
    Require(definitions.find(R"(^celestia\\.private\\.app\\.demo$)") != std::string::npos,
        "Private queue and routing ACLs must have escaped, anchored names.");
    Require(definitions.find("@PRIVATE_HASH@") != std::string::npos, "Private credential should use the injected hash.");

    auto invalid = plan;
    invalid.privateRoute->routingKey = "celestia.private.app.demo-other";
    Require(!RabbitMQ::NormalizePlan(invalid, error), "A neighboring Shard must not pass the prefix check.");
    invalid = plan;
    invalid.privateRoute->queue = "celestia.public.queue";
    Require(!RabbitMQ::NormalizePlan(invalid, error), "The private queue must stay in the Shard namespace.");
    invalid = plan;
    invalid.privateRoute->principal = plan.publicPrincipal;
    Require(!RabbitMQ::NormalizePlan(invalid, error), "Private route requires its own principal and secret.");
    invalid = base;
    invalid.publicPrincipal.passwordReference = "raw-password";
    Require(!RabbitMQ::NormalizePlan(invalid, error), "Raw credentials must be rejected.");
    invalid = base;
    invalid.publicPrincipal.passwordReference = "keyforge://rabbitmq/../other";
    Require(!RabbitMQ::NormalizePlan(invalid, error), "Reference traversal must be rejected.");
    invalid = base;
    invalid.publicPrincipal.user = "guest";
    Require(!RabbitMQ::NormalizePlan(invalid, error), "Default guest principal must be rejected.");
    Require(!RabbitMQ::IsDeploymentId("../demo") && !RabbitMQ::IsDeploymentId("demo --help"),
        "Deployment IDs must not allow directory or command injection.");
}
