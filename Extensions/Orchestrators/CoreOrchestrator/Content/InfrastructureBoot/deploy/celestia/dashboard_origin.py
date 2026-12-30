"""Private read-only origin for published Celestia static releases (Linux).

Run behind a TLS reverse proxy, with a read-only sites mount and a projected
configuration. Never start a CGI handler, execute uploads or serve the root.
"""
from contextlib import ExitStack, contextmanager
import http.server
import ipaddress
import os
from pathlib import Path
import re
import shutil
import socket
import stat
from urllib.parse import unquote

from dashboard_sites import DIGEST, FILE, check, live, profile
from server_registry import BoundedHTTPServer, private_json


MIME = {".html": "text/html; charset=utf-8", ".htm": "text/html; charset=utf-8",
        ".css": "text/css; charset=utf-8", ".txt": "text/plain; charset=utf-8",
        ".js": "text/javascript; charset=utf-8", ".mjs": "text/javascript; charset=utf-8",
        ".json": "application/json", ".xml": "application/xml", ".png": "image/png",
        ".jpeg": "image/jpeg", ".jpg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif",
        ".svg": "image/svg+xml", ".ico": "image/x-icon", ".avif": "image/avif",
        ".woff": "font/woff", ".woff2": "font/woff2", ".ttf": "font/ttf",
        ".mp4": "video/mp4", ".webm": "video/webm", ".mp3": "audio/mpeg"}
CSP = ("default-src 'none'; script-src-attr 'none'; worker-src 'none'; object-src 'none'; "
       "style-src 'self' 'unsafe-inline'; font-src 'self'; img-src 'self' data:; "
       "media-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
NETWORKS = tuple(ipaddress.ip_network(n) for n in
                 ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "::1/128", "fc00::/7"))


def components(target):
    path = target.partition("?")[0]
    check(path.startswith("/") and not path.startswith("//") and "#" not in path and len(path) <= 740)
    parts = [unquote(part, errors="strict") for part in path[1:].split("/")]
    if not parts[-1]:
        parts[-1] = "index.html"
    check(len(parts) <= 12 and all(FILE.fullmatch(part) and not part.endswith((".", " ")) for part in parts))
    check(Path(parts[-1]).suffix.lower() in MIME)
    return parts


@contextmanager
def asset(cfg, host, target):
    # Re-evaluate the exact delegated zone on every request. Neither Host nor
    # a release pathname may select another tenant via a fallback vhost.
    parts = components(target)
    allowed = {rule["network"] for rule in cfg["zones"].values()}
    path, doc, spec = profile(cfg, allowed, "site:" + host)
    # A full host and its current tenant must both be explicitly trusted.
    # No inherited subdomain grants, inline code, external scripts or workers.
    scripts = cfg.get("browser_scripts", {}).get(host) == spec["network"]
    ext = Path(parts[-1]).suffix.lower()
    check(scripts or ext not in (".js", ".mjs"))
    policy = CSP + ("; script-src 'self'; connect-src 'self'" if scripts else "; script-src 'none'")
    digest = live(path, doc)
    check(doc["verified"] > 0 and DIGEST.fullmatch(digest))
    # Resolve each directory using a pinned fd. A rollback can atomically
    # replace the active ID between opens, so check the metadata a second time.
    with ExitStack() as stack:
        parent = None
        for name in (path, "releases", digest, *parts[:-1]):
            parent = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            stack.callback(os.close, parent)
            st = os.fstat(parent)
            check(st.st_uid == os.geteuid() and not st.st_mode & 0o022)
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, "rb") as file:
            st = os.fstat(fd)
            check(stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid() and not st.st_mode & 0o022
                  and st.st_nlink == 1 and 0 <= st.st_size <= 48 * 1024 * 1024)
            current = private_json(path / "site.json")
            check(current["network"] == spec["network"] and current["verified"] > 0
                  and live(path, current) == digest)
            yield file, MIME[ext], st.st_size, policy


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_error(self, code, message=None, explain=None):
        self.close_connection = True
        self.send_response_only(code)
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def do_GET(self):
        self.close_connection = True
        if self.request_version not in {"HTTP/1.1", "HTTP/1.0"} or self.headers.get_all("Transfer-Encoding") or (
                self.headers.get_all("Content-Length", []) not in ([], ["0"])):
            self.send_error(400)
            return
        hosts = self.headers.get_all("Host", [])
        if (len(hosts) != 1 or not re.fullmatch(r"[a-zA-Z0-9.-]+(?::(?:80|443))?", hosts[0])
                or len(self.requestline) > 2048 or self.requestline.split()[1] != self.path):
            self.send_error(400)
            return
        try:
            cfg = private_json(self.server.config_file)["sites"]
            root = Path(cfg["root"])
            check(root.resolve(strict=True) == root)
            host = hosts[0].partition(":")[0].lower()
            with asset(cfg, host, self.path) as (file, content_type, size, policy):
                self.send_response_only(200)
                self.send_header("Content-Length", str(size))
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Security-Policy", policy)
                self.send_header("Cross-Origin-Opener-Policy", "same-origin")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Cross-Origin-Resource-Policy", "same-origin")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                if self.command == "GET":
                    shutil.copyfileobj(file, self.wfile, length=65536)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        except (ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError):
            self.send_error(404)

    do_HEAD = do_GET

    def do_POST(self):
        self.send_error(405)


class Origin(BoundedHTTPServer):
    def __init__(self, path, address="127.0.0.1", port=9081):
        ip = ipaddress.ip_address(address)
        check(any(ip in network for network in NETWORKS))
        self.config_file = Path(path)
        check(self.config_file.is_absolute() and "sites" in private_json(self.config_file))
        self.address_family = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
        super().__init__((str(ip), port), Handler)


if __name__ == "__main__":
    with Origin(os.environ["CELESTIA_DASHBOARD_FILE"], os.getenv("CELESTIA_ORIGIN_ADDRESS", "127.0.0.1"),
                int(os.getenv("CELESTIA_ORIGIN_PORT", "9081"))) as listener:
        listener.serve_forever()
