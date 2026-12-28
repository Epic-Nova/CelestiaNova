"""Loopback is injected only in the isolated RabbitMQ tests, never in the daemon."""
import os
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

import fleet_broker


def profile(identity="publisher"):
    path = Path(os.environ["FLEET_TEST_BROKER_TLS"])
    return dict(host="rabbit.internal", vhost="/", port=int(os.environ["FLEET_TEST_AMQPS_PORT"]),
                ca_file=str(path / "ca.pem"), cert=str(path / (identity + ".pem")),
                key=str(path / (identity + ".key")))


def loopback(test):
    endpoint = patch("fleet_tls.vpn_endpoint", return_value=("127.0.0.1", "lo"))
    test.addCleanup(endpoint.stop)
    endpoint.start()


def connect(test, listener=False):
    uri = urlsplit(Path(os.environ["FLEET_TEST_AMQP"]).read_text().strip())
    with patch("fleet_broker.credential", return_value=dict(username=uri.username, password=uri.password)):
        conn, ch = fleet_broker.connect({"broker": profile()}, listener=listener)
    test.addCleanup(conn.close)
    return ch


def bind(test, channel, subscribers):
    """The test vhost is disposable. Durable bindings must not leak into the next test."""
    fleet_broker.bind_subscribers(channel, {"subscribers": subscribers})
    for host in subscribers:
        queue = fleet_broker.PREFIX + "host." + host
        channel.queue_purge(queue)
        test.addCleanup(channel.queue_delete, queue=queue)
