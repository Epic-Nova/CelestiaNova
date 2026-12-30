"""Offline smoke tests for the shipped Linux launcher and real Canvas menus.

Run from the checkout after a Production build. Only the test directory
receives a copy of the binary, three extensions and a sample network list.
The minimal login fixture omits the transport, so it cannot make a network request.
Add --planner to include CoreOrchestrator and its runtime dependencies.
"""
import argparse
import contextlib
import fcntl
import json
import os
from pathlib import Path
import pty
import re
import select
import shutil
import struct
import subprocess
import tempfile
import termios
import time


def prepare(root, binaries):
    libs = root / "Binaries/Libraries"
    libs.mkdir(parents=True)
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
def client(root, *args, mesh=False, width=98):
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 28, width, 0, 0))
    env = {"TERM": "xterm-256color", "HOME": str(root), "LD_LIBRARY_PATH": str(root / "Binaries/Libraries"),
           "PATH": os.environ["PATH"], "LC_ALL": "C.UTF-8", "CELESTIA_LOCAL_UI_CLIENT": "1" if mesh else "0"}
    proc = subprocess.Popen(["./Binaries/CelestiaNova", *args], env=env, cwd=root,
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
        raise AssertionError((expect, buf[-1500:]))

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
        see("Options", b"\x1b[B\x1b[B\r")
        see("Mouse navigation", b"\x1b[B")
        see("Mouse navigation", b"\r")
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


def planner(root, binaries):
    """Use the same packaged provider from the CLI and the FTXUI form."""
    for module in ("Core/KeyForge", "Core/ContentForge", "Core/SyncForge", "Core/Agents/HTTPAgent",
                   "Core/Agents/TerminalAgent", "Core/Agents/PrivilegeEscalationAgent",
                   "Core/Agents/PackageManagerAgent", "Services/Infrastructure/NovaHttpTransportService",
                   "Orchestrators/CoreOrchestrator"):
        source = Path("Extensions") / module
        name = source.name
        (root / source).mkdir(parents=True)
        shutil.copy(source / f"{name}.json", root / source)
        shutil.copy(binaries / "Libraries" / f"lib{name}-Production.so", root / "Binaries/Libraries")
    scripts = Path("Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot")
    shutil.copytree(scripts / "scripts", root / scripts / "scripts")
    (root / scripts / "deploy").mkdir()
    shutil.copy(scripts / "deploy/infrastructure-bindings.json", root / scripts / "deploy")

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


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--binaries", type=Path, default=Path("Binaries"))
    parser.add_argument("--planner", action="store_true")
    args = parser.parse_args()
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
