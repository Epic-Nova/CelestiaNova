"""Find a working Node runtime for Celestia.command and its Plan subprocesses."""
import os
from pathlib import Path
import re
import subprocess
import sys


def probe(node):
    """Run JS. Installed formula versions cannot detect broken dylib links."""
    try:
        result = subprocess.run([node, "-p", "process.versions.node"], timeout=10,
                                capture_output=True, text=True, errors="replace")
    except (OSError, subprocess.TimeoutExpired) as error:
        print(f"Cannot start {node} · {error}", file=sys.stderr)
        return False
    if result.returncode:
        reason = result.stderr.strip().splitlines()
        detail = reason[0] if reason else f"exit status {result.returncode}"
        print(f"Cannot start {node} · {detail}", file=sys.stderr)
        return False
    version = result.stdout.strip()
    match = re.fullmatch(r"([0-9]+)\.[0-9]+\.[0-9]+(?:[-+].+)?", version)
    if not match or int(match[1]) < 22:
        print(f"Unsupported Node.js version at {node} · {version!r} (22+ required)", file=sys.stderr)
        return False
    print(f"Node.js {version} · {node}", file=sys.stderr)
    return True


def select(brew=None):
    candidates = []
    if brew:
        # Keg-only installations need no brew link or shell profile edits.
        candidates.extend(brew / "opt" / name / "bin" / "node"
                          for name in ("node@24", "node@22", "node"))
    candidates.extend(Path(folder) / "node" for folder in os.get_exec_path()
                      if os.path.isabs(folder))
    seen = set()
    for node in candidates:
        if not node.is_file() or not os.access(node, os.X_OK):
            continue
        actual = node.resolve()
        if actual not in seen and probe(node):
            return node.parent
        seen.add(actual)

    if not brew:
        sys.exit("Install a working Node.js 22+ on PATH and retry.")
    fallback = candidates[0]
    if not fallback.is_file():
        print("Installing Node.js 24 for Celestia via Homebrew…", file=sys.stderr)
        # Keep stdout exclusively for the directory captured by Celestia.command.
        if subprocess.run(["brew", "install", "node@24"], stdout=sys.stderr).returncode:
            sys.exit("Homebrew could not install node@24. Check the errors above.")
        if probe(fallback):
            return fallback.parent
    sys.exit("Node.js 24 could not start. Run 'brew update && brew reinstall node@24' and retry.")


if __name__ == "__main__":
    print(select(Path(sys.argv[1]) if len(sys.argv) > 1 else None))
