"""Offline smoke tests for the shipped Linux launcher and real Canvas menus.

Run from the checkout after a Production build. Only the test directory
receives a copy of the binary, three extensions and a sample network list.
The minimal login fixture omits the transport, so it cannot make a network request.
Add --planner to include CoreOrchestrator, or --directory for real loopback TLS.
"""
import argparse
import contextlib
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
import tempfile
import termios
import time

from NetworkDirectory import signed


TRANSPORT = ("Core/KeyForge", "Core/Agents/HTTPAgent", "Core/Agents/TerminalAgent",
             "Core/Agents/PrivilegeEscalationAgent", "Core/Agents/PackageManagerAgent",
             "Services/Infrastructure/NovaHttpTransportService")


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


@contextlib.contextmanager
def client(root, *args, mesh=False, width=98, trust_file=None, workspace=None, installed=False):
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 28, width, 0, 0))
    env = {"TERM": "xterm-256color", "HOME": str(root), "LD_LIBRARY_PATH": str(root / "Binaries/Libraries"),
           "PATH": os.environ["PATH"], "CELESTIA_FLEET_ROOT": str(root / "fleet"), "LC_ALL": "C.UTF-8", "CELESTIA_LOCAL_UI_CLIENT": "1" if mesh else "0"}
    if trust_file:
        env["SSL_CERT_FILE"] = str(trust_file)
    if workspace:
        env["INFRA_CELESTIA_WORKSPACE"] = str(workspace)
    if installed:
        del env["LD_LIBRARY_PATH"]
    binary = "./bin/CelestiaNova" if installed else "./Binaries/CelestiaNova"
    proc = subprocess.Popen([binary, *args], env=env, cwd=root,
                            stdin=slave, stdout=slave, stderr=slave)
    os.close(slave)

    def see(expect, keys=b""):
        if keys:
            os.write(master, keys)
        end = time.monotonic() + 6
        buf = b""
        while time.monotonic() < end and select.select([master], [], [], max(0, end - time.monotonic()))[0]:
            try:
                part = os.read(master, 16384)
            except OSError:
                break
            if not part:
                break
            buf += part
            text = re.sub(r"\x1b\[[\d;?]*[a-zA-Z]", "", buf.decode(errors="replace"))
            if expect in text:
                return text
        raise AssertionError((expect, re.sub(r"\x1b\[[\d;?]*[a-zA-Z]", "", buf.decode(errors="replace"))[-2600:]))

    try:
        yield see
        assert proc.wait(timeout=5) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        os.close(master)


def run(root):
    with client(root) as see:
        see("› Connect to network")
        # Pointer movement over row 2 changes the detail pane without launch.
        see("Browse installed", b"\x1b[<35;9;6M")
        see("AegisCore", b"\r")
        see("Local workspace", b"\x1b")
        see("Remember login", b"\x1b[B\x1b[B\r")
        see("› [x] Mouse navigation", b"\x1b[B")
        see("› [ ] Mouse navigation", b"\r")
        see("Local workspace", b"\x1b")
        see("ShutdownModule", b"\x1b")
    assert json.loads((root / "Configs/client-options.json").read_text()) == {"mouse": False, "confirmLaunch": True}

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
            see("Import .infraboot", b"\x1b[B\x1b[B\r")
            see("Plan imported.", b"\t" + str(source).encode() + b"\t" * 6 + b"\r")
            copy = private / "owner.infraboot"
            assert copy.read_bytes() == source.read_bytes()
            assert copy.stat().st_mode & 0o777 == 0o600
            if incomplete:
                see("Setup paused.", b"\t\t\r")
                assert list(private.iterdir()) == [copy]
                see("Press Enter to return", b"\x1b[Z\r")
                assert (private / "owner.json").stat().st_mode & 0o777 == 0o600
                assert (private / "env/auth-api.env").is_file()
                assert (private / "secrets/network-portal/session-key").is_file()
                see("Workspace ready.", b"\r")
            else:
                see("Fehlende lokale Vorlagen", b"\t\t\r")
                see("Press Enter to return", b"n\r")
                see("Setup cancelled.", b"\r")
                assert list(private.iterdir()) == [copy]
            see("Local workspace", b"\x1b")
            see("ShutdownModule", b"\x1b")
        assert copy.read_bytes() == source.read_bytes()
        with client(root, width=80, workspace=private, installed=installed) as see:
            see("Connect to network")
            see("Existing owner draft", b"\x1b[B\x1b[B\r")
            see("Local workspace", b"\x1b")
            see("ShutdownModule", b"\x1b")


def planner(root, binaries):
    """Use the same packaged provider from the CLI and the FTXUI form."""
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
        see("Create new plan", b"\x1b[B\x1b[B\r")
        form = root / "form.infraboot"
        request = (str(root) + "\t" + str(form) + "\t\tstorage-api\t\r").encode()
        assert "InfrastructureBoot plan" not in see("Plan saved.", request)
        assert form.read_bytes() == target.read_bytes()
        assert "InfrastructureBoot plan" not in see("Plan validated.", b"\t\r")
        see("Local workspace", b"\x1b")
        see("ShutdownModule", b"\x1b")

    with client(root, width=116) as see:
        see("Connect to network")
        see("Create new plan", b"\x1b[B\x1b[B\r")
        owner = root / "owner.infraboot"
        request = (str(root) + "\t" + str(owner) + "\t\x05" + "\x7f" * 5 + "owner\t\t\r").encode()
        see("Plan saved.", request)
        before = json.loads(owner.read_text())
        assert before["catalog"]["base_url"] == "https://owner.invalid"
        sources = [node for node in before["nodes"] if "source" in node]
        choice = next(i for i, row in enumerate(sources) if not row["source"]["domain"])
        see("Environment file is a path", b"\t\t\r")
        see("Missing Domain", b"\x1b[B" * choice)
        see("app-demo.example.test", b"\r" + b"\t" * 6 + b"app-demo.example.test")
        see("Draft saved.", b"\t\t\r")
        sources[choice]["source"]["domain"] = "app-demo.example.test"
        assert json.loads(owner.read_text()) == before
        assert owner.stat().st_mode & 0o777 == 0o600
        see("Plan validated.", b"\x1b[D\r")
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
            folder = Path(temp)
            runtime = folder / "Installed Client"
            shutil.copytree(args.installed_client, runtime)
            import_and_cancel(runtime, folder, installed=True)
        print("Installed client opened Plan, imported and resumed private drafts, blocked incomplete setup and cancelled before SSH.")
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
