"""Mutually authenticated Celestia primary, follower ingress and host daemon."""
import argparse
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import ssl
import threading
import time
import uuid

from fleet_common import LIMIT, MAX_BATCH, call, check_job, elected, name
from fleet_secrets import authorization


class Node:
    def __init__(self, cfg, worker=None):
        self.cfg, self.worker = cfg, worker
        self.registered = {}
        self.boot = uuid.uuid4().hex

    def register(self):
        while True:
            try:
                call(self.cfg, self.cfg["manager"], "/register",
                     {"host": name(self.cfg["host"]), "boot": self.boot}, mutual=True, timeout=8)
                time.sleep(30)
            except Exception as exc:
                print(json.dumps({"event": "registration-retry", "error": type(exc).__name__}), flush=True)
                time.sleep(3)

    def delegate(self, job, primary, term):
        host = job["host"]
        boot, expires = self.registered.get(host, (None, 0))
        if time.monotonic() >= expires:
            raise RuntimeError("Base daemon has not registered")
        # The primary selects work. Only this host owns the local endpoint map.
        self.fence(primary, term)
        return call(self.cfg, self.cfg["containers"][host], "/delegate",
                    {"primary": primary, "term": term, "job": job, "boot": boot},
                    mutual=True, timeout=220)

    def fence(self, identity, term):
        if type(term) is not int or elected(self.cfg) != (identity, term):
            raise PermissionError("Stale primary lease")

    def run(self, job, term):
        self.fence(self.cfg["instance"], term)
        host = job["host"]
        origin = self.cfg["workers"][host]
        if job["action"] == "assign":
            return call(self.cfg, self.cfg["registry"], f"/v1/fleet/assign/{host}/{job['role']}",
                        {}, **authorization(self.cfg, "controller", "controller_token_file"))
        return call(self.cfg, origin, "/execute", {"term": term, "job": job}, mutual=True, timeout=240)

    def handle(self, route, peer, data):
        if route == "/register" and peer["kind"] == "base":
            host = name(data["host"])
            if host != peer["host"] or host not in self.cfg["containers"]:
                raise PermissionError()
            boot = uuid.UUID(hex=data["boot"]).hex
            self.registered[host] = (boot, time.monotonic() + 90)
            return {"registered": True}
        if route == "/delegate" and peer["kind"] == "manager":
            if not self.worker or not self.cfg.get("manager") or self.boot != data["boot"]:
                raise PermissionError()
            return self.worker.execute(check_job(data["job"]), lambda: self.fence(data["primary"], data["term"]))
        if route == "/execute":
            if peer["kind"] != "primary" or self.cfg.get("manager"):
                raise PermissionError()
            job = check_job(data["job"])
            if job["host"] in self.cfg.get("containers", {}):
                return self.delegate(job, peer["instance"], data["term"])
            if not self.worker:
                raise PermissionError()
            return self.worker.execute(job, lambda: self.fence(peer["instance"], data["term"]))
        jobs = data["jobs"]
        if not isinstance(jobs, list) or not 1 <= len(jobs) <= MAX_BATCH:
            raise ValueError("Invalid batch")
        for job in jobs:
            check_job(job)
            if job["host"] not in peer["hosts"] or job["action"] not in peer["actions"]:
                raise PermissionError()
            if peer["kind"] in {"network", "relay"} and job["action"] == "assign":
                raise PermissionError()
        if route == "/network" and peer["kind"] == "network":
            from fleet_broker import connect, publish
            conn, ch = connect(self.cfg, sender=True)
            try:
                publish(ch, jobs)
                return {"queued": len(jobs)}
            finally:
                conn.close()
        if route != "/batch" or peer["kind"] not in {"relay", "client"}:
            raise PermissionError()
        chained = peer["kind"] == "client"
        if chained != data["chained"]:
            raise PermissionError()
        term = data["term"]
        self.fence(self.cfg["instance"], term)
        results = []
        for job in jobs:
            try:
                result = self.run(job, term)
                results.append({"ok": True, "value": result})
            except PermissionError:
                raise
            except Exception as exc:
                results.append({"ok": False, "error": type(exc).__name__})
                if chained:
                    break
        return {"term": term, "results": results}


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        try:
            self.connection.settimeout(30)
            fp = hashlib.sha256(self.connection.getpeercert(binary_form=True)).hexdigest()
            peer = self.server.node.cfg["peers"].get(fp)
            if not peer:
                raise PermissionError()
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= LIMIT:
                raise ValueError()
            data = self.server.node.handle(self.path, peer, json.loads(self.rfile.read(size)))
            status = 200
        except PermissionError:
            status, data = 403, {"error": "authorization-or-election"}
        except (ValueError, KeyError, TypeError, AttributeError):
            status, data = 400, {"error": "invalid-request"}
        except Exception as exc:
            status, data = 503, {"error": type(exc).__name__}
        payload = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def server(node):
    cfg = node.cfg
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(cfg["cert"], cfg["key"])
    ctx.load_verify_locations(cfg["ca_file"])
    ctx.verify_mode = ssl.CERT_REQUIRED
    httpd = ThreadingHTTPServer((cfg["bind"], cfg["port"]), Handler)
    httpd.node = node
    httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
    return httpd


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("config", type=Path)
    config = json.loads(cli.parse_args().config.read_bytes())
    worker = None
    if "runtime" in config:
        from fleet_host import Host
        worker = Host(config)
    node = Node(config, worker)
    if config.get("runtime") == "embedded" and not all(config.get(k) for k in ("keyforge", "broker", "relays", "manager")):
        raise SystemExit("Embedded base requires enrolled manager, KeyForge, RabbitMQ and relay configuration")
    with server(node) as httpd:
        if worker and config.get("manager"):
            threading.Thread(target=node.register, daemon=True).start()
        if worker and "broker" in config:
            from fleet_broker import watch
            threading.Thread(target=watch, args=(config, "host"), daemon=True).start()
        httpd.serve_forever()
