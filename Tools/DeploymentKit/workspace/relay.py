"""Small bounded TCP bridge. Only server-configured destinations are permitted."""

import socket
import socketserver
import select
import threading


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        if not self.server.slots.acquire(False):
            return
        try:
            self.pipe()
        except (OSError, ValueError, PermissionError):
            pass
        finally:
            self.server.slots.release()

    def pipe(self):
        source = self.client_address[0]
        dest = self.server.resolve(source, True)
        if dest is None:
            return
        addr = self.server.source
        if callable(addr):
            addr = addr(dest)
        with socket.create_connection(
            dest, timeout=4, source_address=(addr, 0) if addr else None
        ) as conn:
            self.request.settimeout(8)
            conn.settimeout(8)
            links = {conn: self.request, self.request: conn}
            while not self.server.ending.is_set():
                ready, _, _ = select.select(list(links), [], [], 2)
                if self.server.resolve(source, bool(ready)) != dest:
                    break
                for sock in ready:
                    block = sock.recv(65536)
                    if not block:
                        return
                    links[sock].sendall(block)


class Relay(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, resolve, source=None):
        self.resolve = resolve
        self.source = source
        self.ending = threading.Event()
        self.slots = threading.BoundedSemaphore(64)
        super().__init__(address, Handler)
        threading.Thread(target=self.serve_forever, args=(0.2,), daemon=True).start()

    def close(self):
        self.ending.set()
        self.shutdown()
        self.server_close()
