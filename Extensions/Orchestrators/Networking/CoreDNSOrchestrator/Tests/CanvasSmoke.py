"""Exercise the Rust Ratatui schema editor over a pseudo-terminal. Requires pexpect."""
from pathlib import Path
import json
import os
import pexpect
import subprocess
import sys
import tempfile


def run(package, root):
    dns = root / "dns"
    dns.mkdir(mode=0o700)
    env = dict(os.environ, CELESTIA_LOG_DIRECTORY=str(root / "logs"),
               CELESTIA_COREDNS_RUNTIME_ROOT=str(dns), TERM="xterm-256color")
    command = [str(package / "bin/CelestiaNova"), "--run-once", "--load-extension",
               "corednsorchestrator", "--status-file", str(root / "status.json")]

    def cli(*args):
        process = subprocess.run(command + list(args), cwd=package, env=env, check=True,
                                 timeout=30, text=True, capture_output=True)
        return next(json.loads(line) for line in process.stdout.splitlines() if line.startswith("{"))

    def edit(keys, prompt, result):
        with pexpect.spawn(command[0], command[1:] + ["--coredns-edit"], cwd=str(package), env=env,
                           encoding="utf-8", timeout=20, dimensions=(32, 112)) as child:
            child.expect_exact("Enter open")
            for key in keys:
                # A pair waits for the prompt that the key should open.
                if isinstance(key, tuple):
                    child.send(key[0])
                    child.expect_exact(key[1])
                else:
                    child.send(key)
            child.expect_exact(prompt)
            child.send("y")
            child.expect_exact(result)
            child.expect(pexpect.EOF)
        assert child.exitstatus == 0, (child.exitstatus, child.signalstatus)

    spec = root / "empty.json"
    spec.write_text(json.dumps(dict(schema_version=1, bindAddress="127.0.0.1", listenPort=10553, zones=[])))
    assert cli("--coredns-apply", str(spec), "--coredns-expect", "0")["revision"] == 1
    down, enter = "\x1b[B", "\r"
    edit(["a", enter, (enter, "A value is required."), "example.test", enter, down, enter, "a", enter, "@", enter,
          down, enter, down, enter, down, enter, "192.0.2.1", enter, "s"],
         "Publish the validated changes?", '"revision":2')
    active = cli("--coredns-show", "active")
    zone, = active["specification"]["zones"]
    assert zone["name"] == "example.test"
    record, = zone["records"]
    assert record["name"] == "@" and record["value"] == "192.0.2.1" and record["type"] == "A"
    # Enter alone must decline a destructive decision. Confirming the next
    # deletion and then discarding the draft still leaves the revision intact.
    edit([("x", "Delete the selected entry?"), enter, "x", "y", "q"], "Discard the entire draft?", '"status":"cancelled"')
    assert cli("--coredns-show", "active") == active
    edit(["x", "y", "s"], "Publish the validated changes?", '"revision":3')
    assert not cli("--coredns-show", "active")["specification"]["zones"]
    print("CanvasCore via PTY: added zone and record, discarded and committed deletion.")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="dns-canvas-") as tmp:
        run(Path(sys.argv[1]).resolve(), Path(tmp).resolve())
