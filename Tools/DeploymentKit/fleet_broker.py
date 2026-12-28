"""RabbitMQ ingress, relay windows and the release-server notification loop."""
import argparse
import json
from pathlib import Path
import ssl
import time

from fleet_common import WINDOWS, MAX_BATCH, call, check_job, digest, name, submit
from fleet_secrets import credential
from fleet_registry import Registry

PREFIX = "celestia.fleet."
INBOX = "Updates"
DEAD = PREFIX + "rejected"


def classify(job, now):
    check_job(job)
    # No caller may delay a retirement. The registry marks new releases immediate.
    priority = "immediate" if job["action"] in {"assign", "retire"} else job.get("priority", "immediate")
    seconds = WINDOWS[priority]
    return PREFIX + priority, (int(now) // seconds + 1) * seconds if seconds else int(now)


def connect(cfg, listener=False, sender=False):
    import pika
    if "broker" in cfg:
        broker = cfg["broker"]
        login = credential(cfg, "rabbitmq")
        ctx = ssl.create_default_context(cafile=cfg["ca_file"])
        opts = pika.SSLOptions(ctx, broker["host"])
        params = pika.ConnectionParameters(host=broker["host"], port=broker.get("port", 5671),
                                           virtual_host=broker["vhost"], ssl_options=opts,
                                           credentials=pika.PlainCredentials(login["username"], login["password"]))
    else:
        params = pika.URLParameters(Path(cfg["broker_file"]).read_text().strip())
        if params.host not in ("127.0.0.1", "::1", "localhost") or "keyforge" in cfg:
            raise ValueError("Remote RabbitMQ requires KeyForge and AMQPS")
    params.blocked_connection_timeout = 15
    params.heartbeat = 900
    conn = pika.BlockingConnection(params)
    channel = conn.channel()
    if listener:
        return conn, channel
    channel.confirm_delivery()
    if sender:
        return conn, channel
    for queue in [INBOX, DEAD, *(PREFIX + p for p in WINDOWS)]:
        channel.queue_declare(queue=queue, durable=True)
    return conn, channel


def send(ch, queue, body):
    import pika
    ch.basic_publish(exchange="", routing_key=queue, mandatory=True, body=json.dumps(body).encode(),
                     properties=pika.BasicProperties(delivery_mode=2, content_type="application/json"))


def publish(ch, jobs):
    for i in range(0, len(jobs), MAX_BATCH):
        send(ch, INBOX, {"jobs": jobs[i:i + MAX_BATCH]})


def distribute(ch, policy, jobs):
    direct = []
    for job in jobs:
        host = name(job["host"])
        if job["action"] == "reconcile" and policy["hosts"][host].get("subscription"):
            queue = PREFIX + "host." + host
            ch.queue_declare(queue=queue, durable=True)
            send(ch, queue, {"jobs": [job]})
        else:
            direct.append(job)
    publish(ch, direct)


def receive(cfg, ch):
    """A read-only host credential can only request a fresh check for its own roles."""
    host = name(cfg["host"])
    method, _, raw = ch.basic_get(PREFIX + "host." + host)
    if not method:
        return
    try:
        if len(raw) > 65536:
            raise ValueError()
        jobs = json.loads(raw)["jobs"]
        if not isinstance(jobs, list) or not 1 <= len(jobs) <= MAX_BATCH:
            raise ValueError()
        for job in jobs:
            if check_job(job)["action"] != "reconcile" or job["host"] != host:
                raise ValueError()
    except (ValueError, KeyError, TypeError, AttributeError):
        ch.basic_reject(method.delivery_tag, requeue=False)
        return
    for origin in cfg["relays"]:
        try:
            reply = call(cfg, origin, "/network", {"jobs": jobs}, mutual=True, timeout=10)
            if reply.get("queued") == len(jobs):
                ch.basic_ack(method.delivery_tag)
                return
        except (RuntimeError, OSError):
            continue
    raise RuntimeError("No enrolled relay accepted the update")


def ingress(ch, now):
    """Any relay may accept work. Confirm durable fan-out before acknowledging ingress."""
    for _ in range(MAX_BATCH):
        method, _, raw = ch.basic_get(INBOX)
        if not method:
            break
        try:
            if len(raw) > 65536:
                raise ValueError()
            jobs = json.loads(raw)["jobs"]
            if not isinstance(jobs, list) or not 1 <= len(jobs) <= MAX_BATCH:
                raise ValueError()
            routes = [(classify(job, now), job) for job in jobs]
        except (ValueError, KeyError, TypeError, AttributeError):
            send(ch, DEAD, {"reason": "invalid-envelope"})
        else:
            for (queue, due), job in routes:
                send(ch, queue, {"due": due, "job": job})
        ch.basic_ack(method.delivery_tag)


def flush(ch, queue, now, dispatch):
    """Take a bounded chunk. Stop at the next UTC bucket, retain failed jobs."""
    batch = {}
    more = False
    for _ in range(MAX_BATCH):
        method, _, raw = ch.basic_get(queue)
        if not method:
            break
        tag = method.delivery_tag
        try:
            entry = json.loads(raw)
            job = check_job(entry["job"])
            if classify(job, now)[0] != queue or type(entry["due"]) is not int:
                raise ValueError()
        except (ValueError, KeyError, TypeError, AttributeError):
            send(ch, DEAD, {"reason": "invalid-window-entry"})
            ch.basic_ack(tag)
            continue
        if entry["due"] > now:
            ch.basic_nack(tag, requeue=True)
            break
        batch.setdefault(digest(job), (job, []))[1].append(tag)
    else:
        more = True
    if not batch:
        return False
    results = dispatch([job for job, tags in batch.values()])["results"]
    if len(results) != len(batch):
        raise RuntimeError("Incomplete primary receipt")
    for result, (job, tags) in zip(results, batch.values()):
        if not result["ok"]:
            # Persistent operational errors must not block other jobs in a bucket.
            send(ch, DEAD, {"job": job, "reason": "execution-failed"})
        for tag in tags:
            ch.basic_ack(tag)
    return more


def watch(cfg, mode):
    registry = Registry(cfg["policy"], cfg["database"]) if mode == "publish" else None
    while True:
        conn = None
        try:
            conn, ch = connect(cfg, listener=mode == "host")
            if registry:
                for host, node in registry.config()["hosts"].items():
                    if node.get("subscription"):
                        ch.queue_declare(queue=PREFIX + "host." + name(host), durable=True)
            next_poll = {}
            # Refresh workload secrets regularly and immediately on reconnect.
            renew = time.monotonic() + 300
            while time.monotonic() < renew:
                now = int(time.time())
                if mode == "host":
                    receive(cfg, ch)
                    conn.sleep(1)
                elif registry:
                    jobs = registry.notices(now)
                    if jobs:
                        distribute(ch, registry.config(), jobs)
                        registry.confirmed(jobs, now)
                    conn.sleep(2)
                else:
                    ingress(ch, now)
                    for key, delay in WINDOWS.items():
                        if now < next_poll.get(key, 0):
                            continue
                        more = flush(ch, PREFIX + key, now, lambda jobs: submit(cfg, jobs, chained=False))
                        if delay and not more:
                            next_poll[key] = (now // delay + 1) * delay
                    conn.sleep(0.5)
        except Exception as exc:
            print(json.dumps({"event": "fleet-retry", "error": type(exc).__name__}), flush=True)
            time.sleep(3)
        finally:
            if conn and conn.is_open:
                try:
                    conn.close()
                except Exception:
                    pass


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("mode", choices=["publish", "relay"])
    cli.add_argument("config", type=Path)
    args = cli.parse_args()
    watch(json.loads(args.config.read_bytes()), args.mode)
