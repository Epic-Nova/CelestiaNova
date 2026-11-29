#include "RabbitMQPlan.h"

#include <algorithm>
#include <set>
#include <sstream>
#include <string_view>

namespace RabbitMQ {
namespace {

constexpr std::string_view PrivatePrefix = "celestia.private.";
constexpr std::string_view PublicPrefix = "celestia.public.";

bool IsLowerAlphaNumeric(char c) {
    return (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9');
}

bool IsNameCharacter(char c) {
    return IsLowerAlphaNumeric(c) || (c >= 'A' && c <= 'Z') || c == '-' || c == '_' || c == '.';
}

bool IsBrokerName(std::string_view value) {
    return !value.empty() && value.size() <= 128 && std::all_of(value.begin(), value.end(), IsNameCharacter);
}

bool IsSecretReference(std::string_view value) {
    constexpr std::string_view Prefix = "keyforge://";
    if (value.size() > 512 || value.substr(0, Prefix.size()) != Prefix) return false;
    value.remove_prefix(Prefix.size());
    while (!value.empty()) {
        const auto slash = value.find('/');
        const auto segment = value.substr(0, slash);
        if (!IsBrokerName(segment) || segment.front() == '.') return false;
        if (slash == std::string_view::npos) return true;
        value.remove_prefix(slash + 1);
    }
    return false;
}

bool IsShardRoute(const std::string& value, const std::string& shardPrefix) {
    return IsBrokerName(value) && (value == shardPrefix || value.rfind(shardPrefix + ".", 0) == 0);
}

std::string ExactJsonRegex(const std::string& name) {
    std::string expression = "^";
    for (char character : name) {
        expression += character == '.' ? R"(\\.)" : std::string(1, character);
    }
    return expression + "$";
}

} // namespace

bool IsDeploymentId(const std::string& value) {
    return !value.empty() && value.size() <= 40 && IsLowerAlphaNumeric(value.front()) &&
        std::all_of(value.begin(), value.end(), [](char c) { return IsLowerAlphaNumeric(c) || c == '-'; });
}

bool NormalizePlan(Plan& plan, std::string& error) {
    if (!IsDeploymentId(plan.deployment) || !IsBrokerName(plan.vhost)) {
        error = "Invalid deployment identifier or virtual host.";
        return false;
    }
    if (!IsBrokerName(plan.publicPrincipal.user) || plan.publicPrincipal.user == "guest" ||
        !IsSecretReference(plan.publicPrincipal.passwordReference)) {
        error = "A non-guest public principal and KeyForge password reference are required.";
        return false;
    }
    std::set<std::string> recipients;
    if (plan.publicShards.size() > 32) {
        error = "At most 32 public Shard inboxes may be declared.";
        return false;
    }
    for (const auto& shard : plan.publicShards) {
        if (!IsBrokerName(shard) || PublicPrefix.size() + shard.size() > 128
            || shard.front() == '.' || shard.back() == '.' || shard.find("..") != std::string::npos
            || !recipients.insert(shard).second) {
            error = "Public inboxes require distinct, exact Shard identifiers.";
            return false;
        }
    }

    if (!plan.privateRoute) return true;

    auto& route = *plan.privateRoute;
    if (!IsBrokerName(route.shard) || route.shard.front() == '.' || route.shard.back() == '.' ||
        route.shard.find("..") != std::string::npos ||
        !IsBrokerName(route.principal.user) || route.principal.user == "guest" ||
        route.principal.user == plan.publicPrincipal.user ||
        !IsSecretReference(route.principal.passwordReference) ||
        route.principal.passwordReference == plan.publicPrincipal.passwordReference) {
        error = "A private route requires a Shard and its own non-guest principal and KeyForge reference.";
        return false;
    }
    const std::string shardPrefix = std::string(PrivatePrefix) + route.shard;
    if (route.queue.empty()) route.queue = shardPrefix;
    if (route.routingKey.empty()) route.routingKey = route.queue;
    if (!IsShardRoute(route.queue, shardPrefix) || !IsShardRoute(route.routingKey, shardPrefix)) {
        error = "The private queue and routing key must be inside the declared Shard namespace.";
        return false;
    }
    return true;
}

std::string BuildDefinitionsTemplate(const Plan& plan) {
    const auto& vhost = plan.vhost;
    const auto& user = plan.publicPrincipal.user;
    const auto& privateRoute = plan.privateRoute;
    std::ostringstream out;
    const auto writeUser = [&out](const std::string& name, const std::string& hashMarker) {
        out << R"({"name":")" << name << R"(","password_hash":")" << hashMarker
            << R"(","hashing_algorithm":"rabbit_password_hashing_sha256","tags":[]})";
    };
    const auto writeExchange = [&out, &vhost](const std::string& name) {
        out << R"({"name":")" << name << R"(","vhost":")" << vhost
            << R"(","type":"topic","durable":true,"auto_delete":false,"internal":false,"arguments":{}})";
    };

    out << R"({"vhosts":[{"name":")" << vhost << R"("}],"users":[)";
    writeUser(user, "@PUBLIC_HASH@");
    if (privateRoute) {
        out << ',';
        writeUser(privateRoute->principal.user, "@PRIVATE_HASH@");
    }
    out << R"(],"permissions":[{"user":")" << user << R"(","vhost":")" << vhost
        << R"(","configure":"^celestia\\.public\\.[A-Za-z0-9_-]+(?:\\.[A-Za-z0-9_-]+)*$","write":"^celestia\\.public(?:\\.[A-Za-z0-9_-]+)*$","read":"^celestia\\.public(?:\\.[A-Za-z0-9_-]+)*$"})";
    if (privateRoute) {
        out << R"(,{"user":")" << privateRoute->principal.user << R"(","vhost":")" << vhost
            << R"(","configure":"^$","write":"^celestia\\.private$","read":")" << ExactJsonRegex(privateRoute->queue) << "\"}";
    }
    out << R"(],"topic_permissions":[{"user":")" << user << R"(","vhost":")" << vhost
        << R"(","exchange":"celestia.public","write":"^celestia\\.public\\.[A-Za-z0-9_-]+(?:\\.[A-Za-z0-9_-]+)*$","read":"^celestia\\.public\\.[A-Za-z0-9_.#*-]+$"})";
    if (privateRoute) {
        out << R"(,{"user":")" << privateRoute->principal.user << R"(","vhost":")" << vhost
            << R"(","exchange":"celestia.private","write":")" << ExactJsonRegex(privateRoute->routingKey) << R"(","read":"^$"})";
    }
    out << R"(],"exchanges":[)";
    writeExchange("celestia.public");
    if (privateRoute) {
        out << ',';
        writeExchange("celestia.private");
    }
    std::ostringstream queues;
    std::ostringstream bindings;
    bool hasInboxes = false;
    const auto declareInbox = [&](std::string_view exchange, const std::string& queue, const std::string& key) {
        if (hasInboxes) {
            queues << ',';
            bindings << ',';
        }
        hasInboxes = true;
        queues << R"({"name":")" << queue << R"(","vhost":")" << vhost
               << R"(","durable":true,"auto_delete":false,"arguments":{}})";
        bindings << R"({"source":")" << exchange << R"(","vhost":")" << vhost
                 << R"(","destination":")" << queue << R"(","destination_type":"queue","routing_key":")"
                 << key << R"(","arguments":{}})";
    };
    for (const auto& shard : plan.publicShards) {
        const auto inbox = std::string(PublicPrefix) + shard;
        declareInbox("celestia.public", inbox, inbox);
    }
    if (privateRoute) {
        declareInbox("celestia.private", privateRoute->queue, privateRoute->routingKey);
    }
    out << R"(],"queues":[)" << queues.str() << R"(],"bindings":[)" << bindings.str();
    out << "]}\n";
    return out.str();
}

std::string BuildCompose(const Plan& plan) {
    return "name: celestia-rabbitmq-" + plan.deployment + R"(
services:
  rabbitmq:
    image: rabbitmq:4-management-alpine@sha256:b768d2e09a809b48458d6c3c32fc2894643a6bfafd76264c120373eff0ee6532
    hostname: rabbitmq
    entrypoint: ["/bin/sh", "/opt/celestia-rabbitmq/start-rabbitmq.sh"]
    restart: unless-stopped
    volumes:
      - rabbitmq-data:/var/lib/rabbitmq
      - ./start-rabbitmq.sh:/opt/celestia-rabbitmq/start-rabbitmq.sh:ro
      - ./definitions.template.json:/opt/celestia-rabbitmq/definitions.template.json:ro
      - ./rabbitmq.conf:/etc/rabbitmq/conf.d/20-celestia.conf:ro
      - type: bind
        source: ./secrets/.env
        target: /opt/celestia-rabbitmq/secrets/.env
        read_only: true
        bind:
          create_host_path: false
    healthcheck:
      test: ["CMD-SHELL", "rabbitmq-diagnostics -q check_running && rabbitmq-diagnostics -q check_local_alarms"]
      interval: 5s
      timeout: 10s
      retries: 8
      start_period: 25s
    networks: [broker]
networks:
  broker:
    internal: true
volumes:
  rabbitmq-data:
)";
}

} // namespace RabbitMQ
