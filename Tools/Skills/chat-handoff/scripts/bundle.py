#!/usr/bin/env python3
"""Package a curated Markdown index and its direct local links. Python 3.9+."""

import argparse
import hashlib
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

FORMATS = {".md", ".txt", ".pdf", ".html", ".svg", ".drawio", ".mmd",
           ".png", ".jpg", ".jpeg", ".webp"}
LINK = re.compile(r"\]\(([^)\n]*)\)")
START = "START-HIER.md"
SUMS = "SHA256SUMS"


def checked(path, root):
    """Allow parent references inside the workspace, never follow symlinks."""
    absolute = Path(os.path.abspath(path))
    relative = absolute.relative_to(root)
    if not relative.parts or any(p.startswith(".") or re.search(r'[\x00-\x1f<>:"\\|?*]', p)
                                 for p in relative.parts):
        raise ValueError(f"Hidden or non-portable path: {relative}")
    if path.resolve(strict=True) != absolute or absolute.is_symlink():
        raise ValueError(f"Symlink or ambiguous path: {relative}")
    if not absolute.is_file() or absolute.suffix.lower() not in FORMATS:
        raise ValueError(f"Expected a document or diagram: {relative}")
    return absolute


def collect(root, index):
    root = root.resolve(strict=True)
    index = checked(index, root)
    files = {}
    seen = {START.casefold(), SUMS.casefold()}

    def rebase(match):
        raw = match.group(1)
        url = urlsplit(raw)
        if url.scheme in {"http", "https"} and url.hostname and url.username is None:
            return match.group()
        if raw.startswith("#"):
            return match.group()
        name = unquote(url.path, errors="strict")
        if (not name or url.scheme or url.netloc or url.query or name.startswith("/")
                or "\\" in name or ":" in name or "(" in raw or any(c.isspace() for c in raw)):
            raise ValueError(f"Use a relative, URL-encoded file link at offset {match.start()}")
        target = checked(index.parent / name, root)
        arc = target.relative_to(root).as_posix()
        if target == index:
            arc = START
        elif arc not in files:
            if arc.casefold() in seen:
                raise ValueError(f"Conflicting archive name: {arc}")
            seen.add(arc.casefold())
            files[arc] = target
        fragment = "#" + url.fragment if url.fragment else ""
        return "](" + quote(arc) + fragment + ")"

    text = index.read_text(encoding="utf-8-sig")
    if not text.strip():
        raise ValueError("Empty handoff index")
    if re.search(r"^\s*\[[^\]]+\]:\s", text, re.M):
        raise ValueError("Use inline links in the index")
    return LINK.sub(rebase, text).encode("utf-8"), files


def write_bundle(path, start, files):
    if path.suffix.lower() != ".zip":
        raise ValueError("Output must be a ZIP file")
    with tempfile.TemporaryFile(dir=path.parent) as tmp:
        hashes = {}
        with ZipFile(tmp, "w", ZIP_DEFLATED) as archive:
            for name in [START, *sorted(files)]:
                data = start if name == START else files[name].read_bytes()
                archive.writestr(name, data)
                hashes[name] = hashlib.sha256(data).hexdigest()
            manifest = "".join(f"{digest}  {name}\n" for name, digest in hashes.items())
            archive.writestr(SUMS, manifest.encode("utf-8"))
        with ZipFile(tmp) as archive:
            if set(archive.namelist()) != set(hashes) | {SUMS} or archive.read(SUMS) != manifest.encode():
                raise BadZipFile("File list mismatch")
            for name, expected in hashes.items():
                if hashlib.sha256(archive.read(name)).hexdigest() != expected:
                    raise BadZipFile(f"Content mismatch: {name}")
        tmp.seek(0)
        with path.open("xb") as output:
            try:
                while block := tmp.read(1024 * 1024):
                    output.write(block)
                output.flush()
            except OSError:
                output.close()
                path.unlink()
                raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path, help="Common project directory")
    parser.add_argument("--index", required=True, type=Path, help="UTF-8 Markdown handoff")
    parser.add_argument("--zip", type=Path, help="New ZIP path. Omit for a dry run.")
    args = parser.parse_args()
    try:
        start, files = collect(args.root, args.index)
        for name in sorted(files):
            print(name)
        print(f"{len(files)} documents plus {START} and {SUMS}")
        if args.zip:
            write_bundle(args.zip, start, files)
            print(f"Verified archive: {args.zip}")
    except (ValueError, OSError, BadZipFile) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
