"""Private service lifecycle shared by the package and fleet extensions."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ctypes
import hmac
import signal
import ipaddress
import json
import os
from pathlib import Path
import sqlite3
import ssl
import stat
import sys
import threading
from urllib.parse import urlsplit

from fleet_common import secret


def private_config(path):
    path = Path(path)
    mode = path.lstat()
    if (not path.is_absolute() or not stat.S_ISREG(mode.st_mode) or mode.st_uid not in (0, os.geteuid())
            or mode.st_mode & 0o077 or mode.st_size > 1024 * 1024):
        raise ValueError("Expected a private absolute configuration file")
    return json.loads(path.read_bytes())


def check_tokens(paths):
    used = set()
    for path in paths:
        mode = Path(path).lstat()
        if (not Path(path).is_absolute() or not stat.S_ISREG(mode.st_mode) or mode.st_mode & 0o077
                or mode.st_uid not in (0, os.geteuid())):
            raise ValueError("Expected a private credential file")
        token = secret(path)
        if token in used or not token.isascii():
            raise ValueError("Each private service identity needs its own credential")
        used.add(token)


def origin(value):
    parsed = urlsplit(value)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.query or parsed.fragment or
            parsed.path not in ("", "/") or parsed.username is not None or parsed.password is not None):
        raise ValueError("A private HTTPS origin is required")
    return value


class PrivateServer(ThreadingHTTPServer):
    """Bound TCP processing and perform TLS handshakes in workers, never in accept()."""
    request_queue_size = 64
    daemon_threads = True

    def __init__(self, cfg, handler):
        address = ipaddress.IPv4Address(cfg["bind"])
        if not (address.is_loopback or any(address in ipaddress.ip_network(cidr)
                                           for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))):
            raise ValueError("Select an explicit private network or loopback address")
        if type(cfg["port"]) is not int or not 0 <= cfg["port"] <= 65535:
            raise ValueError("Invalid service port")
        workers = cfg.get("workers", 32)
        if type(workers) is not int or not 1 <= workers <= 256:
            raise ValueError("Invalid worker limit")
        self.slots = threading.BoundedSemaphore(workers)
        self.cfg = cfg
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.tls.minimum_version = ssl.TLSVersion.TLSv1_3
        self.tls.verify_mode = ssl.CERT_REQUIRED
        self.tls.load_verify_locations(cafile=cfg["ca_file"])
        self.tls.load_cert_chain(cfg["cert"], cfg["key"])
        super().__init__((str(address), cfg["port"]), handler)

    def process_request(self, request, client_address):
        if not self.slots.acquire(False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            request.settimeout(8)
            with self.tls.wrap_socket(request, server_side=True) as tls:
                tls.settimeout(30)
                self.finish_request(tls, client_address)
        except (OSError, ssl.SSLError):
            pass
        except Exception:
            self.handle_error(request, client_address)
        finally:
            request.close()
            self.slots.release()

    def handle_error(self, request, address):
        print('{"event":"service-request-failed"}', file=sys.stderr, flush=True)


class ControlHandler(BaseHTTPRequestHandler):
    def parse_request(self):
        if not super().parse_request():
            return False
        # Reject ambiguous framing, and never replay an unread body as a new request.
        self.close_connection = True
        if (self.headers.get("Transfer-Encoding") is not None or
                len(self.headers.get_all("Content-Length", [])) > 1 or
                len(self.headers.get_all("Authorization", [])) > 1 or
                (self.headers.get("Content-Length") is not None and
                 (not self.headers["Content-Length"].isascii() or
                  not self.headers["Content-Length"].isdigit() or len(self.headers["Content-Length"]) > 10)) or
                "?" in self.path or "#" in self.path or ";" in self.path):
            self.reply(400, {"error": "invalid_request"})
            return False
        return True

    def log_message(self, fmt, *args):
        # Paths, bodies and credentials must never appear in service logs.
        pass

    def reply(self, status, payload):
        data = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/healthz":
            self.reply(200, {"status": "ok"})
        else:
            self.reply(404, {"error": "not_found"})

    def do_POST(self):
        try:
            raw = self.headers.get("Authorization", "")
            if not raw.startswith("Bearer ") or not raw.isascii() or not raw.isprintable():
                raise PermissionError()
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= 65536:
                raise ValueError()
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError()
            result = self.control(raw[7:], data)
            self.reply(200, result)
        except (KeyError, PermissionError):
            self.reply(403, {"error": "not_authorized"})
        except (ValueError, TypeError, LookupError, AttributeError):
            self.reply(409, {"error": "invalid_or_stale_assignment"})
        except (RuntimeError, OSError, sqlite3.Error):
            self.reply(503, {"error": "service_unavailable"})

    def require(self, key, token):
        if not hmac.compare_digest(secret(self.server.cfg[key]), token):
            raise PermissionError()


def launch(build, manage):
    os.umask(0o077)
    try:
        if "NOVA_SUPERVISOR_PID" in os.environ:
            # PR_SET_PDEATHSIG protects against an unclean Celestia shutdown.
            parent = int(os.environ["NOVA_SUPERVISOR_PID"])
            if ctypes.CDLL(None).prctl(1, signal.SIGTERM, 0, 0, 0) or os.getppid() != parent:
                raise RuntimeError("Supervisor unavailable")
        mode, path, *args = sys.argv[1:]
        cfg = private_config(path)
        if mode == "serve" and not args:
            with build(cfg) as server:
                print(json.dumps({"status": "listening", "port": server.server_port}), flush=True)
                sys.stdout = sys.stderr
                server.serve_forever()
        elif mode == "admin" and len(args) == 1:
            print(json.dumps(manage(cfg, json.loads(args[0])), separators=(",", ":")), flush=True)
        else:
            raise ValueError()
    except Exception as exc:
        print(json.dumps({"status": "failed", "error": type(exc).__name__}), flush=True)
        raise SystemExit(1)


def start_broker(cfg, mode, state):
    if cfg.get("publisher"):
        import pika  # fail startup explicitly on incomplete installations
        from fleet_broker import watch
        broker = private_config(cfg["publisher"])
        threading.Thread(target=watch, args=(broker, mode), kwargs={"registry": state}, daemon=True).start()
