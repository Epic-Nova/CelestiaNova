"""Offline smoke tests for real Canvas menus on Linux and macOS.

Use --installed-client PREFIX for a packaged local planner on either platform.
For raw Linux binaries, run from the checkout after a Production build. Only the test directory
receives a copy of the binary, three extensions and a sample network list.
The minimal login fixture omits the transport, so it cannot make a network request.
Add --planner to include CoreOrchestrator, or --directory for real loopback TLS.
"""
import argparse
import contextlib
import codecs
import fcntl
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import pty
import re
import select
import shutil
import ssl
import struct
import threading
import subprocess
import sys
import tempfile
import termios
import time

from NetworkDirectory import signed


MACOS = sys.platform == "darwin"
TRANSPORT = ("Core/KeyForge", "Core/Agents/HTTPAgent", "Core/Agents/TerminalAgent",
             "Core/Agents/PrivilegeEscalationAgent", "Core/Agents/PackageManagerAgent",
             "Services/Infrastructure/NovaHttpTransportService")
F1, F2, F3 = b"\x1bOP", b"\x1bOQ", b"\x1bOR"
DOWN, UP, ENTER, BACK, TAB, REVERSE_TAB = b"\x1b[B", b"\x1b[A", b"\r", b"\x1b", b"\t", b"\x1b[Z"


def modules(root, binaries, names):
    for module in names:
        source = Path("Extensions") / module
        name = source.name
        (root / source).mkdir(parents=True)
        shutil.copy(source / f"{name}.json", root / source)
        shutil.copy(binaries / "Libraries" / f"lib{name}-Production.so", root / "Binaries/Libraries")


def prepare(root, binaries, *, transport=False):
    libs = root / "Binaries/Libraries"
    libs.mkdir(parents=True)
    if transport:
        modules(root, binaries, TRANSPORT)
    (root / "Configs").mkdir()
    shutil.copy("Configs/networks.example.json", root / "Configs/networks.json")
    shutil.copy(binaries / "CelestiaNova", root / "Binaries")
    for name in ("NovaCore", "CanvasCore", "AegisCore", "SignalCore"):
        shutil.copy(binaries / "Libraries" / f"lib{name}-Production.so", libs)
        if name != "NovaCore":
            source = Path("Extensions/Core") / name
            (root / source).mkdir(parents=True)
            shutil.copy(source / f"{name}.json", root / source)
            if (source / "MenuDefinitions").exists():
                shutil.copytree(source / "MenuDefinitions", root / source / "MenuDefinitions")


class CanvasScreen:
    """Track Ratatui's cursor-addressed frame deltas using the standard library."""
    sequence = re.compile(r"\x1b\[([?0-9;]*)([A-Za-z])")

    def __init__(self, width):
        self.width = width
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.tail = ""
        self.clear()

    def clear(self):
        self.grid = [[" "] * self.width for _ in range(28)]
        self.x = self.y = 0

    def feed(self, chunk):
        text = self.tail + self.decoder.decode(chunk)
        self.tail = ""
        pos = 0
        while pos < len(text):
            if text[pos] == "\x1b":
                match = self.sequence.match(text, pos)
                if not match:
                    if len(text) - pos < 24:
                        self.tail = text[pos:]
                        break
                    pos += 1
                    continue
                args, code = match.groups()
                if code in "Hf":
                    row, _, col = args.partition(";")
                    self.x, self.y = int(col or 1)-1, int(row or 1)-1
                elif (code == "J" and args == "2") or (args == "?1049" and code == "h"):
                    self.clear()
                pos = match.end()
                continue
            c = text[pos]
            if c == "\r":
                self.x = 0
            elif c == "\n":
                self.y += 1
            elif c.isprintable():
                if self.y < 28 and self.x < self.width:
                    self.grid[self.y][self.x] = c
                self.x += 1
            pos += 1
        return "\n".join("".join(row) for row in self.grid)


@contextlib.contextmanager
def client(root, *args, mesh=False, width=98, trust_file=None, workspace=None, installed=False):
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 28, width, 0, 0))
    env = {"TERM": "xterm-256color", "HOME": str(root), "LD_LIBRARY_PATH": str(root / "Binaries/Libraries"),
           "PATH": os.environ["PATH"], "CELESTIA_FLEET_ROOT": str(root / "fleet"),
           "CELESTIA_DISABLE_DESKTOP_SESSION": "1",
           "LC_ALL": "en_US.UTF-8" if MACOS else "C.UTF-8", "CELESTIA_LOCAL_UI_CLIENT": "1" if mesh else "0"}
    if trust_file:
        env["SSL_CERT_FILE"] = str(trust_file)
    if workspace:
        env["INFRA_CELESTIA_WORKSPACE"] = str(workspace)
    if installed:
        del env["LD_LIBRARY_PATH"]
    binary = "./bin/CelestiaNova" if installed else "./Binaries/CelestiaNova"
    # Crossterm queries /dev/tty before stdout. Without setsid the client
    # measures the developer's terminal, not the fixed-size PTY above.
    proc = subprocess.Popen([binary, *args], env=env, cwd=root, start_new_session=True,
                            stdin=slave, stdout=slave, stderr=slave)
    os.close(slave)

    display = CanvasScreen(width)

    def see(expect, keys=b"", *, also=""):
        if keys:
            os.write(master, keys)
        # A cold hosted Mac may need to load the dylibs, Python and Node.
        end = time.monotonic() + (30 if MACOS else 12)
        buf = b""
        while time.monotonic() < end and select.select([master], [], [], max(0, end - time.monotonic()))[0]:
            try:
                part = os.read(master, 16384)
            except OSError:
                break
            if not part:
                break
            screen = display.feed(part)
            buf += part
            text = re.sub(r"\x1b\[[\d;?]*[a-zA-Z]", "", buf.decode(errors="replace"))
            if expect and expect in screen and also in screen and ("\x1b[?25l" in buf.decode(errors="ignore")):
                return screen
            if expect is not None and expect in text:
                if expect == "ShutdownModule":
                    return text
        if expect is None:
            # Keep draining the final frame and terminal reset. Waiting for
            # exit with a full PTY can block the writer on a large screen.
            return
        raise AssertionError((expect, "\n".join("".join(line).rstrip() for line in display.grid)[-2100:]))

    try:
        yield see
        assert proc.wait(timeout=15 if MACOS else 5) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        os.close(master)


def run(root):
    with client(root) as see:
        see("› Connect to network")
        # Pointer movement over Extensions changes the detail pane without launch.
        see("Browse installed", b"\x1b[<35;9;15M")
        see("AegisCore", b"\r")
        see("Local workspace", b"\x1b")
        see("Remember login", b"\x1b[B\x1b[B\r")
        see("› [x] Mouse navigation", b"\x1b[B")
        see("› [ ] Mouse navigation", b"\r")
        see("Local workspace", b"\x1b")
        see("ShutdownModule", b"\x1b")
    assert json.loads((root / "Configs/client-options.json").read_text()) == {"mouse": False, "confirmLaunch": True, "language": "en"}

    with client(root) as see:
        see("Connect to network")
        see("Epic Nova", b"\r")
        see("native sign-in transport", b"\r")
        see("Local workspace", b"\x1b")
        see("AegisCore", b"\x1b[B\r")
        see("Local workspace", b"\x1b")
        see("ShutdownModule", b"\x1b")

    # Verify an offline cache from the real publisher. The transport is
    # intentionally absent. Refresh must preserve the last valid directory.
    first, *_rest, pin = signed(root)
    (root / "Configs/networks.json").unlink()
    cache = root / "Runtime/network-directory/catalogue.json"
    cache.parent.mkdir(parents=True, mode=0o700)
    shutil.copy(pin, root / "Configs/network-directory.json")
    shutil.copy(first, cache)
    with client(root, mesh=True) as see:
        page = see("Aurora community")
        assert "Refresh trusted networks" in page
        see("Refresh requires HTTPAgent", b"\x1b[B\x1b[B\x1b[B\r")
        see("ShutdownModule", b"\x1b")
    (root / "Configs/network-directory.json").unlink()
    shutil.copy("Configs/networks.example.json", root / "Configs/networks.json")

    # Use a fixture for the daemon lease. The service loader quite correctly
    # refuses to start service-mode libraries from a writable temporary tree.
    status = root / "Runtime/status/service-status.json"
    status.parent.mkdir(parents=True, exist_ok=True)
    now = int(time.time())
    snapshot = {"managed": {"running": True, "schema_version": 1, "captured_at": now,
                            "expires_at": now + 40, "requested": ["signalcore"]},
                "extensions": [{"id": name, "loaded": True} for name in ("signalcore", "canvascore")]}
    status.write_text(json.dumps(snapshot))
    with client(root) as see:
        see("Refresh status")
        see("ShutdownModule", b"\x1b")
    snapshot["managed"]["running"] = False
    status.write_text(json.dumps(snapshot))
    with client(root) as see:
        see("Local workspace")
        see("ShutdownModule", b"\x1b")

    fleet = root / "fleet"
    receipt = fleet / "journal/service.json"
    receipt.parent.mkdir(parents=True, mode=0o700)
    uid = "a" * 32
    profile = fleet / "instances" / uid / "share/celestianova/shipping-extensions.json"
    profile.parent.mkdir(parents=True)
    ids = ["signalcore", "canvascore"]
    profile.write_text(json.dumps({"schema_version": 1, "requested": ["signalcore"], "extensions": ids}))
    receipt.write_text(json.dumps({"active": {"id": uid, "handle": "b" * 64, "extensions": ids}}))
    with client(root) as see:
        see("Refresh status")
        see("ShutdownModule", b"\x1b")
    with client(root, "--load-extension", "canvascore") as see:
        see("Responsibilities")
        see("ShutdownModule", b"\x1b")
    receipt.unlink()

    with client(root, "--load-extension", "signalcore") as see:
        see("Refresh status")
        see("ShutdownModule", b"\x1b")
    (root / "Configs/responsibilities.json").write_text(json.dumps({"schema_version": 1, "extensions": ["signalcore"]}))
    with client(root, "--load-extension", "canvascore", width=60) as see:
        see("Responsibilities")
        see("Refresh status", b"\r")
        see("Responsibilities", b"\x1b")
        see("ShutdownModule", b"\x1b")

    with client(root, mesh=True) as see:
        page = see("Aurora community")
        assert "› Epic Nova" in page and "Local development" in page and "› Extensions" not in page
        see("ShutdownModule", b"\x1b")
    cli = subprocess.run(["./Binaries/CelestiaNova", "--load-extension", "signalcore"], cwd=root,
                         env={"CELESTIA_LOCAL_UI_CLIENT": "1", "LD_LIBRARY_PATH": str(root / "Binaries/Libraries")},
                         timeout=5, capture_output=True)
    assert cli.returncode == 2 and b"does not accept local CLI" in cli.stderr


def check_directory(root):
    """Fetch a signed list over a real local HTTPS connection and reject tampering."""
    (root / "Configs/networks.json").unlink()
    key, cert = root / "localhost.key", root / "localhost.pem"
    subprocess.run(["openssl", "req", "-x509", "-nodes", "-newkey", "ec",
                    "-pkeyopt", "ec_paramgen_curve:prime256v1", "-keyout", key, "-out", cert,
                    "-days", "1", "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"],
                   check=True, capture_output=True)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get("Authorization"), self.headers.get("Cookie")))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(self.server.payload)))
            self.end_headers()
            self.wfile.write(self.server.payload)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.socket = context.wrap_socket(server.socket, server_side=True)
        origin = f"https://localhost:{server.server_port}"
        first, *_rest, pin = signed(root, origin=origin)
        shutil.copy(pin, root / "Configs/network-directory.json")
        server.payload = first.read_bytes()
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            with client(root, mesh=True, trust_file=cert) as see:
                see("Refresh trusted networks")
                see("Verified directory revision 1", b"\x1b[B\x1b[B\r")
                cache = root / "Runtime/network-directory/catalogue.json"
                assert cache.read_bytes() == first.read_bytes()
                server.payload = first.read_bytes().replace(b"aurora", b"altered")
                see("Refresh failed", b"\x1b[B\x1b[B\x1b[B\r")
                assert cache.read_bytes() == first.read_bytes()
                see("ShutdownModule", b"\x1b")
            assert seen == [("/.well-known/celestia-networks.json", None, None)] * 2
        finally:
            server.shutdown()
            thread.join(timeout=3)


def installed_shortcuts(root):
    with client(root, installed=True, width=58) as see:
        see("Esc Quit    1/5")
        see("› Plan", b"3")
        see("Ubuntu owner", ENTER)
        page = see("Service map", F2)
        for action in ("Edit services", "Import .infraboot", "Prepare files", "Set up server", "Apply update"):
            assert action in page, action
        see("No file selected.", TAB * 7 + ENTER)
        see("› Plan", BACK)
        see("ShutdownModule", BACK)
    with client(root, "--celest", installed=True) as see:
        see("Command console")
        see("Built-ins", b"help\r")
        see("ShutdownModule", BACK)
    with client(root, "--celest", "progress", installed=True) as see:
        see("Live progress")
        # Progress runs without loading extensions and has no shutdown log.
        see(None, BACK)


def installed_update(root, folder):
    """Run the actual Plan dispatcher against a recorder in our disposable install."""
    private = folder / "update workspace"
    private.mkdir(mode=0o700)
    updater = root / "Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/owner_update.py"
    original = updater.read_bytes()
    try:
        updater.write_text(
            "import json, sys\n"
            "from pathlib import Path\n"
            "Path('update-args.json').write_text(json.dumps(sys.argv[1:]))\n"
            "sys.exit(2)\n"
        )
        with client(root, installed=True, width=98, workspace=private) as see:
            see("Connect to network")
            see("Ubuntu owner example", DOWN * 2 + ENTER)
            see("Apply update", F2)
            see("Update cancelled.", TAB * 10 + ENTER)
            see("Local workspace", BACK)
            see("ShutdownModule", BACK)
        assert json.loads((root / "update-args.json").read_text()) == [
            "--canvas", "--language", "en", "--workspace", str(private)]
        assert not list(private.iterdir())
    finally:
        updater.write_bytes(original)


def installed_topology(root, folder):
    private = folder / "map workspace"
    private.mkdir(mode=0o700)
    with client(root, installed=True, width=116, workspace=private) as see:
        see("Esc Quit")
        see("Ubuntu owner example", b"3" + ENTER)
        see("Topology controls", b"?")
        see("Preview only", BACK)
        see("4 results", b"!")
        see("Data 4", BACK)
        # Inspect a row by mouse and verify that details intercept input.
        see("Name", TAB)
        see("Import example", b"\x1b[<0;8;5M")
        see("Preview only", BACK)
        see("Nothing matches", b"/nothing-here")
        see("Data 4", BACK)
        see("1 result", b"/auth-api" + ENTER)
        page = see("Import example", ENTER)
        assert "Requires" in page and "Used by" in page
        see("Application databases", b"\x1b[C")
        see("Identity and permissions", b"\x1b[D")
        see("Preview only", BACK)
        see("11 results", b" ")
        see("Data 4", BACK)
        assert not list(private.iterdir())
        # The example is imported only after a separate action in details.
        see("Import example", b"/portfolio-api" + ENTER * 2)
        see("Plan imported.", ENTER)
        copy = private / "owner.infraboot"
        original = copy.read_bytes()
        assert copy.stat().st_mode & 0o777 == 0o600
        see("Edit service", ENTER)
        see("portfolio-api  /  Missing", ENTER)
        see("Draft discarded.", BACK)
        assert copy.read_bytes() == original and list(private.iterdir()) == [copy]
        # Wait for the footer too, the first controls can arrive in an earlier PTY read.
        assert "Create new plan" in see("Pin Git", F2)
        see("Epgenix/Portfolio.git", F3)
        see("Setup cancelled.", BACK)
        assert copy.read_bytes() == original and list(private.iterdir()) == [copy]
        see("Your workspace", F1)
        see("Create new plan", BACK)
        see("Ubuntu owner plan", F2)
        see("Local workspace", BACK)
        see("ShutdownModule", BACK)


def installed_preferences(root):
    """Only alter reversible UI preferences in the private copy, never login retention."""
    prefs = root / "Configs/client-options.json"
    for before, after in (("x", " "), (" ", "x")):
        with client(root, installed=True, width=136) as see:
            page = see("Esc Quit    1/5")
            for label in ("Local workspace", "› Connect to network", "Extensions", "Plan", "Options", "Quit"):
                assert label in page, label
            see("› Options", UP * 2)
            see("› [ ] Remember login", ENTER)
            for label in ("Mouse navigation", "Confirm extension launch"):
                see(f"› [{before}] {label}", DOWN)
                see(f"› [{after}] {label}", ENTER)
            see("› Language", DOWN)
            see("› Back", DOWN)
            see("› Options", ENTER)
            see("› Quit", DOWN)
            see("ShutdownModule", ENTER)
        assert json.loads(prefs.read_text()) == {"mouse": after == "x", "confirmLaunch": after == "x", "language": "en"}


def installed_language(root):
    with client(root, installed=True, width=136) as see:
        see("Connect to network")
        see("Remember login", UP * 2 + ENTER)
        see("› Language", DOWN * 3)
        see("› Sprache", ENTER)
        see("Lokaler Arbeitsbereich", BACK)
        see("ShutdownModule", BACK)
    with client(root, installed=True, width=136) as see:
        see("Netzwerk verbinden")
        see("Anmeldung merken", UP * 2 + ENTER)
        see("› Sprache", DOWN * 3)
        see("› Language", ENTER)
        see("Local workspace", BACK)
        see("ShutdownModule", BACK)


def installed_network_gate(root):
    """Do not activate a gateway, refresh the directory or enter any credentials."""
    def selection(page):
        for label in ("› Epic Nova", "Local development", "Sign in with a network", "administrator", "Options", "Back"):
            assert label in page, label
        assert "Network Dashboard" not in page

    with client(root, installed=True, width=136) as see:
        see("› Connect to network")
        selection(see("Esc Back    1/4", ENTER))
        see("› Local development", DOWN)
        see("› Options", DOWN)
        see("› [ ] Remember login", ENTER)
        see("› Back", UP)
        see("› Options", ENTER)
        see("› Back", DOWN)
        see("› Connect to network", ENTER)
        see("ShutdownModule", BACK)

    with client(root, installed=True, width=136, mesh=True) as see:
        page = see("Esc Back    1/4")
        selection(page)
        for label in ("Local workspace", "› Extensions", "› Plan"):
            assert label not in page, label
        see("ShutdownModule", BACK)

    # Mesh mode must reject a local CLI action before extension startup.
    refusal = subprocess.run(
        ["./bin/CelestiaNova", "--load-extension", "signalcore"], cwd=root,
        env={"HOME": str(root), "PATH": os.environ["PATH"], "CELESTIA_DISABLE_DESKTOP_SESSION": "1",
             "CELESTIA_LOCAL_UI_CLIENT": "1", "CELESTIA_FLEET_ROOT": str(root / "fleet")},
        timeout=30, capture_output=True)
    assert refusal.returncode == 2 and b"does not accept local CLI" in refusal.stderr

    # A broken local directory must disable the chooser, not silently use a
    # fallback gateway. Never proceed from the main menu to a login attempt.
    catalog = root / "Configs/networks.json"
    with catalog.open("x") as stream:
        json.dump({"schema_version": 1, "networks": [{"invalid": True}]}, stream)
    try:
        with client(root, installed=True, width=146) as see:
            see("Network access disabled")
            see("Network login requires AegisCore and a valid network catalogue.", ENTER)
            see("ShutdownModule", BACK)
    finally:
        catalog.unlink()


def installed_responsibilities(root):
    with client(root, "--load-extension", "signalcore", installed=True) as see:
        page = see("› Refresh status")
        assert "Local workspace" not in page and "Responsibilities" not in page
        see("ShutdownModule", BACK)
    with client(root, "--load-extension", "signalcore", "--load-extension", "coreorchestrator",
                installed=True, width=66) as see:
        page = see("Esc Back    1/2")
        assert "Responsibilities" in page and "› SignalCore" in page and "CoreOrchestrator" in page
        see("› CoreOrchestrator", DOWN)
        see("› Refresh status", ENTER)
        see("› CoreOrchestrator", BACK)
        see("ShutdownModule", BACK)


def installed_extensions(root):
    # The same menus expose real actions. Select only list rows and status or
    # CLI help, never the buttons that send HTTP, open a shell or install software.
    menus = [
        ("AegisCore", "› Epic Nova"),
        ("CanvasCore", "› [ ] Remember login"),
        ("ContentForge", "Package Registry"),
        ("CoreOrchestrator", "› Refresh status"),
        ("HTTPAgent", "HTTP Network Agent"),
        ("KeyForge", "› Refresh status"),
        ("NovaHttpTransportService", "› Refresh status"),
        ("PackageManagerAgent", "System Installation Progress"),
        ("PrivilegeEscalationAgent", "Administrator permissions"),
        ("SignalCore", "› Refresh status"),
        ("SyncForge", "› Refresh status"),
        ("TerminalAgent", "Terminal Environment"),
    ]
    with client(root, installed=True, width=136) as see:
        see("› Connect to network")
        see("Browse installed", b"\x1b[<35;9;15M")
        page = see(f"Esc Back    1/{len(menus)}", ENTER)
        assert all(name in page for name, _ in menus)
        assert "› AegisCore" in page and "aegiscore  · " in page
        for index, (name, title) in enumerate(menus):
            cursor = "› " + name
            if index:
                see(cursor, DOWN)
            see(title, ENTER)
            if name == "HTTPAgent":
                see("Shift+Tab goes back", F1)
                see("F1 Info", BACK)
            if name == "CoreOrchestrator":
                see("› Plan infrastructure", DOWN)
                see("› Setup profiles", DOWN)
                see("› Auto", ENTER)
                see("› Expert", UP * 2)
                see("› Enable scaling for this service", ENTER)
                see("› Expert", BACK)
                see("› Setup profiles", BACK)
                see("› Lifecycle actions", DOWN)
                see("› Validate config", ENTER)
                details = see("confirmation", DOWN)
                assert "required" in details
                see("› Lifecycle actions", BACK)
                see("› CLI reference", DOWN * 3)
                see("› --describe-infrastructure-offering", ENTER)
                see("› Close", ENTER)
                see("› --describe-infrastructure-offering", BACK)
                see("› CLI reference", BACK)
            elif name == "KeyForge":
                see("› Test login challenge", DOWN)
                see("Local challenge generated and discarded.", ENTER)
                see("› Configuration inputs", DOWN)
                see("KEYFORGE_ROOT_KEY_FILE", ENTER)
                see("› Configuration inputs", BACK)
            elif name == "NovaHttpTransportService":
                see("› Capabilities", DOWN)
                see("› Secure HTTPS", ENTER)
                see("› Verified downloads", DOWN)
                see("› Capabilities", BACK)
            elif name == "SignalCore":
                see("› Refresh status", ENTER)
                see("› Recent signals", DOWN)
                see("› Information", ENTER)
                see("› Recent signals", BACK)
                see("› Connections", DOWN)
                see("› Uses  AegisCore", ENTER)
                see("› Close", ENTER)
                see("› Uses  AegisCore", BACK)
                see("› Connections", BACK)
                see("› Back", DOWN * 2)
                see(cursor, ENTER)
                continue
            elif name == "SyncForge":
                see("› Capabilities", DOWN)
                see("› updates.check", ENTER)
                see("› Capabilities", BACK)
            see(cursor, BACK)
        see("› Extensions", BACK)
        see("ShutdownModule", BACK)


def discard_service_changes(see, plan, copy):
    """Edit a domain and port in memory, checking forward and reverse focus order."""
    original = copy.read_bytes()
    sources = [row["source"] for row in plan["nodes"] if "source" in row]
    missing = next(n for n, src in enumerate(sources) if src["enabled"] and not src["domain"])
    see("Build in the selected folder", REVERSE_TAB + ENTER)
    assert "Domain" in see("Missing", DOWN * missing)
    see("draft.example.test", ENTER + TAB * 7 + b"draft.example.test")
    see("Draft discarded.", TAB * 3 + ENTER)
    assert copy.read_bytes() == original
    see("Build in the selected folder", ENTER)
    missing_port = next(n for n, src in enumerate(sources) if src["enabled"] and not src["port"])
    assert "Repository" in see("Missing", DOWN * missing_port)
    # Services → Discard → Save draft → last field (Container port).
    see("45678", REVERSE_TAB * 3 + b"45678")
    see("Draft discarded.", BACK)
    assert copy.read_bytes() == original


def custom_owner_sources(root, folder):
    """Both paths diagnose imported web URLs. Explicit Save fixes plain host/repo links."""
    private = folder / "edited owner"
    private.mkdir(mode=0o700)
    copy = private / "owner.infraboot"
    plan = root / "Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/examples/ubuntu22-owner.infraboot"
    data = json.loads(plan.read_bytes())
    for node in data["nodes"]:
        source = node.get("source")
        if source and "" in source.values():
            source["enabled"] = False
        if node["id"] == "novaverse":
            source.update(repository="https://github.com/example/sample/", domain="https://Site.Example.test/")
    copy.write_text(json.dumps(data))
    copy.chmod(0o600)
    with client(root, width=108, workspace=private, installed=True) as see:
        see("Connect to network")
        see("Ubuntu owner plan", DOWN * 2 + ENTER)
        see("Existing owner draft", F2)
        see("6/12", TAB * 5)
        see("novaverse / Repository", ENTER)
        see("Back to Plan", TAB * 4 + ENTER, also="novaverse / Repository")
        see("Service map", ENTER)
        see("Build in the selected folder", REVERSE_TAB * 3 + ENTER)
        see("Review normalized Git", REVERSE_TAB * 2 + ENTER)
        see("Plan validated.", REVERSE_TAB + ENTER)
        see("Create missing local", TAB * 4 + ENTER)
        see("Setup cancelled.", BACK)
        see("Local workspace", BACK)
        see("ShutdownModule", BACK)
    assert set(private.iterdir()) == {copy, private / ".lock"}
    entry = next(n["source"] for n in json.loads(copy.read_bytes())["nodes"] if n["id"] == "novaverse")
    assert entry["repository"] == "https://github.com/example/sample.git"
    assert entry["domain"] == "site.example.test"


def import_and_cancel(root, folder, *, installed=False):
    """Use the real local UI, validation and setup dispatcher. Decline before SSH."""
    plan = Path("Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/examples/ubuntu22-owner.infraboot")
    if installed:
        plan = root / plan
    for incomplete in (True, False):
        private = folder / ("private draft" if incomplete else "private setup")
        source = folder / ("download draft.infraboot" if incomplete else "selected plan.infraboot")
        data = json.loads(plan.read_bytes())
        if not incomplete:
            for node in data["nodes"]:
                if "source" in node and "" in node["source"].values():
                    node["source"]["enabled"] = False
        source.write_text(json.dumps(data))
        source.chmod(0o644)
        with client(root, width=98, workspace=private, installed=installed) as see:
            see("Connect to network")
            see("Ubuntu owner example", DOWN * 2 + ENTER)
            see("Service map", F2)
            see("Plan imported.", b"\t" + str(source).encode() + b"\t" * 6 + b"\r")
            copy = private / "owner.infraboot"
            assert copy.read_bytes() == source.read_bytes()
            assert copy.stat().st_mode & 0o777 == 0o600
            if incomplete:
                if installed:
                    discard_service_changes(see, data, copy)
                # Discard returns to Edit services. Otherwise focus remains on Import.
                see("Setup paused.", TAB * (3 if installed else 2) + ENTER)
                assert list(private.iterdir()) == [copy]
                see("Back to Plan", b"\x1b[Z\r")
                assert (private / "owner.json").stat().st_mode & 0o777 == 0o600
                assert (private / "env/auth-api.env").is_file()
                assert (private / "secrets/network-portal/session-key").is_file()
                see("Workspace ready.", b"\r")
            else:
                see("Create missing local", b"\t\t\r")
                see("Setup cancelled.", BACK)
                assert list(private.iterdir()) == [copy]
                see("Create missing local", ENTER)
                see("WireGuard only", TAB + ENTER)
                see("Use existing PIV 9a", TAB + ENTER)
                see("Choose a local handle", DOWN*3)
                see("Absolute path", ENTER)
                see("Refresh USB status", BACK)
                see("Setup cancelled.", BACK)
            see("Local workspace", b"\x1b")
            see("ShutdownModule", b"\x1b")
        assert copy.read_bytes() == source.read_bytes()
        with client(root, width=80, workspace=private, installed=installed) as see:
            see("Connect to network")
            see("Ubuntu owner plan", DOWN * 2 + ENTER)
            see("Existing owner draft", F2)
            if installed and incomplete:
                see("6/12", TAB * 5)
                see("Plan validated.", ENTER)
            see("Local workspace", b"\x1b")
            see("ShutdownModule", b"\x1b")


def planner(root, binaries):
    """Use the same packaged provider from the CLI and the Ratatui form."""
    shutil.copy(binaries / "NovaOwnerCanvas", root / "Binaries")
    modules(root, binaries, (*TRANSPORT, "Core/ContentForge", "Core/SyncForge", "Orchestrators/CoreOrchestrator"))
    scripts = Path("Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot")
    shutil.copytree(scripts / "scripts", root / scripts / "scripts")
    shutil.copytree(scripts / "examples", root / scripts / "examples")
    (root / scripts / "deploy").mkdir()
    shutil.copy(scripts / "deploy/infrastructure-bindings.json", root / scripts / "deploy")
    import_and_cancel(root, root)

    target = root / "cli.infraboot"
    for action in ("create", "validate"):
        args = ["./Binaries/CelestiaNova", "--run-once", "--load-extension", "coreorchestrator",
                "--infrastructure-workspace", str(root), "--infrastructure-catalog-base", "local",
                f"--{action}-infrastructure-plan", str(target)]
        if action == "create":
            args.extend(["--infrastructure-offerings", "storage-api"])
        subprocess.run(args, cwd=root, env={"PATH": os.environ["PATH"], "HOME": str(root),
                       "LD_LIBRARY_PATH": str(root / "Binaries/Libraries")}, capture_output=True, check=True, timeout=15)

    with client(root, width=116) as see:
        see("Connect to network")
        see("Ubuntu owner example", DOWN * 2 + ENTER)
        see("Create new plan", F2)
        form = root / "form.infraboot"
        request = (str(root) + "\t" + str(form) + "\t\tstorage-api\t\r").encode()
        assert "InfrastructureBoot plan" not in see("Plan saved.", request)
        assert form.read_bytes() == target.read_bytes()
        assert "InfrastructureBoot plan" not in see("Plan validated.", b"\t\r")
        see("Local workspace", b"\x1b")
        see("ShutdownModule", b"\x1b")

    with client(root, width=116) as see:
        see("Connect to network")
        see("Ubuntu owner example", DOWN * 2 + ENTER)
        see("Create new plan", F2)
        owner = root / "owner.infraboot"
        request = (str(root) + "\t" + str(owner) + "\t\x05" + "\x7f" * 5 + "owner\t\t\r").encode()
        see("Plan saved.", request)
        before = json.loads(owner.read_text())
        assert before["catalog"]["base_url"] == "https://owner.invalid"
        sources = [node for node in before["nodes"] if "source" in node]
        choice = next(i for i, row in enumerate(sources) if not row["source"]["domain"])
        see("Build in the selected folder", b"\t\t\r")
        see("Missing Domain", b"\x1b[B" * choice)
        see("app-demo.example.test", b"\r" + b"\t" * 7 + b"app-demo.example.test")
        see("Draft saved.", b"\t\t\r")
        sources[choice]["source"]["domain"] = "app-demo.example.test"
        assert json.loads(owner.read_text()) == before
        assert owner.stat().st_mode & 0o777 == 0o600
        see("Plan validated.", b"\x1b[D\r")
        see("Build in the selected folder", TAB + ENTER)
        see("Advanced", ENTER + UP)
        see("KeyForge · APP_KEY", REVERSE_TAB * 4 + ENTER)
        see("Create if missing", DOWN)
        see("Edit services", ENTER)
        see("Draft saved.", TAB + ENTER)
        auth = next(n for n in json.loads(owner.read_bytes())["nodes"] if n["id"] == "auth-api")
        assert auth["configuration_depth"] == "advanced"
        assert auth["app_key_ref"] == "keyforge://auth-api/APP_KEY" and auth["app_key_policy"] == "create"
        see("Plan validated.", REVERSE_TAB + ENTER)
        see("Local workspace", b"\x1b")
        see("ShutdownModule", b"\x1b")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--binaries", type=Path, default=Path("Binaries"))
    parser.add_argument("--planner", action="store_true")
    parser.add_argument("--installed-client", type=Path, help="Local planner install prefix to test in isolation")
    parser.add_argument("--directory", action="store_true")
    args = parser.parse_args()
    if args.installed_client:
        with tempfile.TemporaryDirectory() as temp:
            # macOS aliases /var and /tmp to /private. The actual import path
            # intentionally rejects symlinks in any parent of a selected file.
            folder = Path(temp).resolve(strict=True)
            runtime = folder / "Installed Client"
            # Never inherit a developer's saved preferences, network catalogue
            # or active service assignments from a previously used installation.
            def skip_state(source, _names):
                return {"Configs", "Runtime", "fleet"} if Path(source) == args.installed_client else set()

            shutil.copytree(args.installed_client, runtime, ignore=skip_state)
            from OwnerAskpassPty import check as check_askpass
            check_askpass(runtime / "bin/NovaOwnerCanvas")
            from OwnerTouchPty import check as check_touch
            check_touch(runtime)
            installed_shortcuts(runtime)
            installed_update(runtime, folder)
            installed_topology(runtime, folder)
            installed_preferences(runtime)
            installed_language(runtime)
            installed_network_gate(runtime)
            installed_extensions(runtime)
            installed_responsibilities(runtime)
            import_and_cancel(runtime, folder, installed=True)
            custom_owner_sources(runtime, folder)
        print("Installed client passed home, settings, network gate, 12 extensions, managed roles and Plan. Cancelled before SSH.")
        raise SystemExit(0)
    with tempfile.TemporaryDirectory() as directory:
        runtime = Path(directory)
        prepare(runtime, args.binaries)
        run(runtime)
    print("Canvas launch, hover, local preferences, managed roles and network chooser passed.")
    if args.planner:
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory)
            prepare(runtime, args.binaries)
            planner(runtime, args.binaries)
        print("Planner CLI and Canvas saved identical .infraboot files and both validated.")
    if args.directory:
        with tempfile.TemporaryDirectory() as temp:
            runtime = Path(temp)
            prepare(runtime, args.binaries, transport=True)
            check_directory(runtime)
        print("Canvas HTTPS directory refresh and signed cache protection passed.")
