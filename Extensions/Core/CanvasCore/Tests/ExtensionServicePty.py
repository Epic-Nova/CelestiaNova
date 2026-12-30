"""Open and discard real Linux service forms without secrets or a worker."""
import argparse
from pathlib import Path
import shutil
import tempfile

from ClientMenuPty import BACK, DOWN, ENTER, F1, client, modules, prepare


def run(binaries):
    for name, title in (("NovaFleetRegistryService", "Manage fleet"), ("NovaPackageService", "Manage packages")):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            module = f"Services/Infrastructure/{name}"
            prepare(root, binaries)
            modules(root, binaries, (module,))
            schema = Path("Extensions") / module / "Content/management.schema.json"
            (root / schema.parent).mkdir()
            shutil.copy(schema, root / schema)
            # No worker script or service config in this fixture. A cancel
            # must exit before worker startup and report a discarded draft.
            with client(root, "--load-extension", name.lower(), width=70) as see:
                see("› Refresh status")
                see("› " + title, DOWN)
                see("› Cancel", ENTER)
                see("› " + title, ENTER)
                see("› Cancel", ENTER)
                see("› Open editor", DOWN)
                see("s validate and save", ENTER)
                see("Follow the breadcrumb", F1)
                see("s validate and save", BACK)
                see("Discard the entire draft?", b"q")
                see("s validate and save", BACK)
                see("Discard the entire draft?", b"q")
                see("Draft discarded.", b"y")
                see("ShutdownModule", BACK)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binaries", type=Path, required=True)
    run(parser.parse_args().binaries.resolve())
    print("Both private service menus opened and discarded changes.")
