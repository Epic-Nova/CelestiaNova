# RabbitMQ Orchestrator

The extension manages a local RabbitMQ Compose project under
`CELESTIA_RUNTIME_ROOT/rabbitmq/<deployment>`. Each deployment gets an internal
bridge network, a named data volume, and separate broker health checks. The
orchestrator calls the local Docker CLI through TerminalAgent. The RabbitMQ
image consumes its standard startup definitions.
[RabbitMQ definitions](https://www.rabbitmq.com/docs/definitions)

Set `RABBITMQ_USER` and set `RABBITMQ_PASSWORD` to a KeyForge reference.
`RABBITMQ_VHOST` defaults to `celestia`. The public principal publishes to
`celestia.public` and can bind queues in the `celestia.public.<consumer>`
namespace. Set `RABBITMQ_PUBLIC_SHARDS` to a comma-separated list of exact
Shard IDs to create durable recipient inboxes. A message with routing key
`celestia.public.<shard>` is routed into that inbox without inspection by
other recipients. Participants using the same public principal share access
within this public namespace.

To create a private route, set `RABBITMQ_PRIVATE_SHARD`,
`RABBITMQ_PRIVATE_USER` and `RABBITMQ_PRIVATE_PASSWORD`. The queue defaults to
`celestia.private.<shard>` and the routing key defaults to that queue name.
Overrides must stay within the declared Shard namespace. The private
principal can publish to the exact key on `celestia.private` and consume
from the selected queue. Queue access and topic routing use independent
RabbitMQ checks. [RabbitMQ access control](https://www.rabbitmq.com/docs/access-control)

The Linux daemon resolves both passwords via KeyForge's existing local
deployment contract. Use the daemon's configured systemd credentials and
pass the reference names through the RabbitMQ parameters. Both accounts are
created with empty management tags. The container imports salted hashes from
its private temporary directory.

Run the desired command with a lowercase deployment identifier. Validation
supports both platforms. Apply requires Linux and the local Docker daemon.

```sh
CelestiaNova --load-extension rabbitmqorchestrator --run-once --rabbitmq-validate internal-messaging
CelestiaNova --load-extension rabbitmqorchestrator --run-once --rabbitmq-apply internal-messaging
CelestiaNova --load-extension rabbitmqorchestrator --run-once --rabbitmq-probe internal-messaging
CelestiaNova --load-extension rabbitmqorchestrator --run-once --rabbitmq-stop internal-messaging
```

Apply waits for readiness and is repeatable for the saved plan. Broker
definitions merge into persisted state. A change to principals, references,
queues, or routes therefore needs an explicit ACL migration on the broker.
Stopping retains the volume and protected deployment files. Restrict
membership of the broker network when attaching workloads. External
listeners require a separate TLS and network policy.
