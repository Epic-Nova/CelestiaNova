#!/usr/bin/python3
"""Transfer a role-specific CelestiaRuntime package under an independent approval."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import struct
import sys
import tempfile
import zipfile


MAX_ARCHIVE = 1024**3
MAX_HEADER = 4096
MAX_INVENTORY = 2 * 1024 * 1024
MAX_FILES = 16000
MAX_CENTRAL_DIRECTORY = (MAX_FILES + 1) * (46 + 512)
CHUNK = 1024 * 1024
ROLE_ROOTS = {
    "gateway": {"novagatewayservice"},
    "keyforge": {"keyforge"},
    "primary": {"novaapiservice", "novaauthenticationproviderservice", "meshcore", "pulsecore"},
    "storage": {"novastorageservice"},
    "cdn": {"novacdnservice"},
    "coredns": {"corednsorchestrator"},
}
MACHINES = {"linux-amd64": 62, "linux-arm64": 183}
HOST_MACHINES = {"x86_64": "linux-amd64", "aarch64": "linux-arm64"}
REQUEST_FIELDS = {"version", "host", "role", "platform", "plan_sha256", "sha256sums_sha256"}
POLICY_PATH = Path("/etc/celestianova/infrastructure-native-policy.json")
INVENTORY = "SHA256SUMS"
PROFILE = "share/celestianova/shipping-extensions.json"
EXECUTABLE = "bin/CelestiaNova"
EXECUTABLE_FILES = {EXECUTABLE, "share/celestianova/bin/celest"}
REQUIRED_FILES = {EXECUTABLE, PROFILE, "Binaries/libNovaCore-Production.so", "share/celestianova/systemd/celestianova.service"}
ALLOWED_DIRECTORIES = {"bin", "Binaries", "Content", "Extensions", "share"}
SHA256 = re.compile(r"[0-9a-f]{64}")
SEGMENT = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9._+-]{0,127}")
EXTENSION = re.compile(r"[a-z0-9][a-z0-9-]{0,127}")
SHARED_LIBRARY = re.compile(r"(lib[a-zA-Z0-9._+-]+)\.so")


class ShippingError(ValueError):
    pass


def strict_json(data):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ShippingError("Duplicate JSON field.")
            result[key] = value
        return result

    return json.loads(data, object_pairs_hook=unique)


def valid_digest(value):
    return isinstance(value, str) and SHA256.fullmatch(value) is not None


def valid_host(value):
    if not isinstance(value, str) or value == "local" or len(value) > 253:
        return False
    if re.fullmatch(r"[0-9.]+", value):
        octets = value.split(".")
        return len(octets) == 4 and all(
            re.fullmatch(r"0|[1-9][0-9]{0,2}", octet) and int(octet) <= 255 for octet in octets
        )
    return all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in value.split("."))


def validate_request(request):
    if (not isinstance(request, dict) or request.keys() != REQUEST_FIELDS
            or type(request["version"]) is not int or request["version"] != 1
            or not valid_host(request["host"])
            or not isinstance(request["role"], str) or request["role"] not in ROLE_ROOTS
            or not isinstance(request["platform"], str) or request["platform"] not in MACHINES
            or not valid_digest(request["plan_sha256"]) or not valid_digest(request["sha256sums_sha256"])):
        raise ShippingError("Invalid native Shipping request.")
    return request


def allowed_file(name):
    if name == INVENTORY:
        return True
    parts = name.split("/")
    folded = name.lower()
    return (len(name) <= 512 and len(parts) >= 2 and parts[0] in ALLOWED_DIRECTORIES
            and all(SEGMENT.fullmatch(part) for part in parts)
            and not folded.startswith("content/logs/")
            and not folded.endswith((".log", ".pem", ".p12", ".pfx", ".key")))


def plain_file(path):
    metadata = path.lstat()
    if not stat.S_ISREG(metadata.st_mode) or getattr(metadata, "st_file_attributes", 0) & 0x400:
        raise ShippingError("Expected a regular Shipping file.")
    return metadata


def bounded_file(path, maximum):
    size = plain_file(path).st_size
    if not 0 < size <= maximum:
        raise ShippingError("Invalid Shipping metadata size.")
    with path.open("rb") as source:
        data = source.read(maximum + 1)
    if len(data) != size:
        raise ShippingError("Shipping metadata changed while it was read.")
    return data


def checked_inventory(data, expected_digest):
    if not 0 < len(data) <= MAX_INVENTORY or hashlib.sha256(data).hexdigest() != expected_digest:
        raise ShippingError("Shipping inventory does not match the approved digest.")
    files = {}
    folded = set()
    for line in data.decode("ascii").splitlines():
        entry = re.fullmatch(r"([0-9a-f]{64}) [ *]\./(.+)", line)
        if not entry:
            raise ShippingError("Invalid Shipping inventory entry.")
        digest, name = entry.groups()
        if not allowed_file(name) or name == INVENTORY or name.lower() in folded:
            raise ShippingError("Unsafe or duplicate Shipping inventory entry.")
        files[name] = digest
        folded.add(name.lower())
    if len(files) > MAX_FILES or not REQUIRED_FILES <= files.keys():
        raise ShippingError("Incomplete Shipping inventory.")
    return files


def verify_profile(directory, request, inventory):
    profile = strict_json(bounded_file(directory / PROFILE, MAX_INVENTORY))
    if not isinstance(profile, dict) or profile.keys() != {"schema_version", "requested", "extensions"}:
        raise ShippingError("Invalid Shipping extension profile.")
    requested, extensions = profile["requested"], profile["extensions"]
    if (type(profile["schema_version"]) is not int or profile["schema_version"] != 1
            or not all(isinstance(items, list) and all(isinstance(item, str) and EXTENSION.fullmatch(item)
                                                      for item in items) for items in (requested, extensions))
            or set(requested) != ROLE_ROOTS[request["role"]] or len(set(requested)) != len(requested)
            or not set(requested) <= set(extensions) or len(set(extensions)) != len(extensions)):
        raise ShippingError("Shipping extension profile does not match the selected role.")

    with (directory / EXECUTABLE).open("rb") as executable:
        elf = executable.read(20)
    if (len(elf) != 20 or elf[:7] != b"\x7fELF\x02\x01\x01"
            or int.from_bytes(elf[18:20], "little") != MACHINES[request["platform"]]):
        raise ShippingError("Shipping executable does not match the approved Linux platform.")

    included = set(extensions)
    descriptors = set()
    for name in inventory:
        if not name.startswith("Extensions/") or not name.endswith(".json"):
            continue
        descriptor = strict_json(bounded_file(directory / name, MAX_INVENTORY))
        if not isinstance(descriptor, dict) or not isinstance(descriptor.get("id"), str) or descriptor["id"] not in included:
            continue
        library = SHARED_LIBRARY.fullmatch(descriptor.get("file", ""))
        if not library or f"Binaries/{library[1]}-Production.so" not in inventory or descriptor["id"] in descriptors:
            raise ShippingError("Shipping bundle omits an included module or has duplicate descriptors.")
        descriptors.add(descriptor["id"])
    if descriptors != included:
        raise ShippingError("Shipping bundle omits one or more included extension descriptors.")


def inventory_tree(directory):
    if directory.is_symlink() or not directory.is_dir():
        raise ShippingError("Expected a regular Shipping bundle directory.")
    files = set()
    entries = 0

    def walk_error(error):
        raise error

    for root, directories, names in os.walk(directory, onerror=walk_error, followlinks=False):
        entries += len(directories) + len(names)
        if entries > MAX_FILES * 2:
            raise ShippingError("Shipping bundle contains too many filesystem entries.")
        for name in directories:
            path = Path(root) / name
            metadata = path.lstat()
            if not stat.S_ISDIR(metadata.st_mode) or getattr(metadata, "st_file_attributes", 0) & 0x400:
                raise ShippingError("Shipping bundle contains a linked directory.")
        for name in names:
            path = Path(root) / name
            plain_file(path)
            files.add(path.relative_to(directory).as_posix())
            if len(files) > MAX_FILES + 1:
                raise ShippingError("Shipping bundle contains too many files.")
    return files


def copy_hashed(source, destination, maximum):
    hasher = hashlib.sha256()
    size = 0
    while data := source.read(CHUNK):
        size += len(data)
        if size > maximum:
            raise ShippingError("Shipping file exceeds its size bound.")
        destination.write(data)
        hasher.update(data)
    return size, hasher.hexdigest()


def pack(directory, request_path, request):
    validate_request(request)
    data = bounded_file(directory / INVENTORY, MAX_INVENTORY)
    inventory = checked_inventory(data, request["sha256sums_sha256"])
    if inventory_tree(directory) != inventory.keys() | {INVENTORY}:
        raise ShippingError("Files in the Shipping bundle do not match the approved inventory.")
    verify_profile(directory, request, inventory)
    # The caller provides a private temporary directory and always discards it.
    with request_path.open("xb") as output:
        output.write(json.dumps(request, separators=(",", ":")).encode("ascii") + b"\n")
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED, allowZip64=False) as archive:
            archive.writestr(INVENTORY, data)
            remaining = MAX_ARCHIVE - len(data)
            for name, expected in sorted(inventory.items()):
                path = directory / name
                size = plain_file(path).st_size
                if size > remaining:
                    raise ShippingError("Shipping bundle exceeds the transfer size limit.")
                with path.open("rb") as source, archive.open(name, "w") as member:
                    actual_size, actual = copy_hashed(source, member, size)
                if actual != expected or actual_size != size:
                    raise ShippingError("Shipping file does not match the approved inventory.")
                remaining -= size
        if output.tell() > MAX_ARCHIVE:
            raise ShippingError("Shipping archive exceeds the transfer size limit.")


def check_zip_directory(archive_path, envelope_size):
    with archive_path.open("rb") as source:
        size = os.fstat(source.fileno()).st_size
        if size < 22 or source.read(4) != b"PK\x03\x04":
            raise ShippingError("Expected a bounded Shipping ZIP archive.")
        source.seek(-22, os.SEEK_END)
        marker, disk, central_disk, disk_count, count, directory_size, offset, comment_size = struct.unpack(
            "<4s4H2IH", source.read(22)
        )
    if (marker != b"PK\x05\x06" or disk or central_disk or comment_size or disk_count != count
            or not 0 < count <= MAX_FILES + 1 or not 0 < directory_size <= MAX_CENTRAL_DIRECTORY
            or size - 22 - directory_size != offset - envelope_size):
        raise ShippingError("Invalid Shipping ZIP directory.")


def sync_directory(path):
    if os.name != "posix":
        return
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def unpack(archive_path, directory, request, envelope_size):
    check_zip_directory(archive_path, envelope_size)
    with zipfile.ZipFile(archive_path) as archive:
        entries = archive.infolist()
        if (len(entries) > MAX_FILES + 1 or sum(entry.file_size for entry in entries) > MAX_ARCHIVE
                or any(not allowed_file(entry.orig_filename) or entry.flag_bits & 1 or entry.extra or entry.comment
                       or entry.compress_type != zipfile.ZIP_STORED or entry.compress_size != entry.file_size
                       for entry in entries)):
            raise ShippingError("Unsupported Shipping archive entries.")
        if len({entry.filename for entry in entries}) != len(entries):
            raise ShippingError("Duplicate Shipping archive entry.")
        listing = archive.getinfo(INVENTORY)
        if not 0 < listing.file_size <= MAX_INVENTORY:
            raise ShippingError("Invalid Shipping inventory size.")
        data = archive.read(listing)
        inventory = checked_inventory(data, request["sha256sums_sha256"])
        if set(archive.namelist()) != inventory.keys() | {INVENTORY}:
            raise ShippingError("Shipping archive does not exactly match the approved inventory.")
        with (directory / INVENTORY).open("xb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        for name, expected in inventory.items():
            target = directory / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(name) as source, target.open("xb") as output:
                size, digest = copy_hashed(source, output, archive.getinfo(name).file_size)
                if size != archive.getinfo(name).file_size or digest != expected:
                    raise ShippingError("Transferred file does not match the approved inventory.")
                target.chmod(0o755 if name in EXECUTABLE_FILES else 0o644)
                output.flush()
                os.fsync(output.fileno())
        verify_profile(directory, request, inventory)
        for folder, _, _ in os.walk(directory, topdown=False):
            sync_directory(folder)


def confirm_staged(directory, request):
    if directory.is_symlink():
        raise ShippingError("Existing staged release is a linked directory.")
    data = bounded_file(directory / INVENTORY, MAX_INVENTORY)
    inventory = checked_inventory(data, request["sha256sums_sha256"])
    if inventory_tree(directory) != inventory.keys() | {INVENTORY}:
        raise ShippingError("Existing staged release differs from the approved inventory.")
    for name, expected in inventory.items():
        path = directory / name
        if os.name == "posix" and stat.S_IMODE(plain_file(path).st_mode) != (0o755 if name in EXECUTABLE_FILES else 0o644):
            raise ShippingError("Existing staged release has unexpected file permissions.")
        with path.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != expected:
                raise ShippingError("Existing staged release differs from the approved inventory.")


def receive(source, approval, staging_root, local_platform, recheck_approval=None):
    header = source.readline(MAX_HEADER + 1)
    if len(header) > MAX_HEADER or not header.endswith(b"\n"):
        raise ShippingError("Invalid native Shipping request envelope.")
    request = validate_request(strict_json(header))
    if request != validate_request(approval) or request["platform"] != local_platform:
        raise ShippingError("The receiver has no matching approved request for this host and platform.")
    destination = staging_root / (request["role"] + "-" + request["sha256sums_sha256"])
    with tempfile.TemporaryDirectory(prefix=".incoming-", dir=staging_root) as work:
        private = Path(work)
        archive_path = private / "package.zip"
        with archive_path.open("xb") as archive:
            copy_hashed(source, archive, MAX_ARCHIVE)
        package = private / "package"
        package.mkdir()
        unpack(archive_path, package, request, len(header))
        if recheck_approval is not None and recheck_approval() != (approval, staging_root):
            raise ShippingError("The receiver's approval changed during transfer.")
        if destination.exists() or destination.is_symlink():
            confirm_staged(destination, request)
        else:
            try:
                package.rename(destination)
            except OSError:
                if not destination.is_dir():
                    raise
                confirm_staged(destination, request)
        sync_directory(staging_root)
    return {"status": "staged", **request}


def receiver_policy():
    metadata = plain_file(POLICY_PATH)
    if metadata.st_uid != 0 or metadata.st_mode & 0o022:
        raise ShippingError("Shipping receiver policy must be protected by the target administrator.")
    policy = strict_json(bounded_file(POLICY_PATH, MAX_HEADER))
    if not isinstance(policy, dict) or policy.keys() != {"approval", "staging_directory"}:
        raise ShippingError("Invalid Shipping receiver policy.")
    root = Path(policy["staging_directory"])
    if not root.is_absolute() or root.resolve(strict=True) != root:
        raise ShippingError("Expected an absolute canonical receiver staging directory.")
    metadata = root.stat()
    if not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.geteuid() or metadata.st_mode & 0o077:
        raise ShippingError("Shipping staging directory must be private to the receiver account.")
    return policy["approval"], root


def main():
    parser = argparse.ArgumentParser()
    subcommands = parser.add_subparsers(dest="action")
    sender = subcommands.add_parser("pack")
    sender.add_argument("header")
    sender.add_argument("directory", type=Path)
    sender.add_argument("output", type=Path)
    arguments = parser.parse_args()
    try:
        if arguments.action == "pack":
            pack(arguments.directory, arguments.output, strict_json(arguments.header))
        else:
            if sys.platform != "linux":
                raise ShippingError("Shipping receiver requires Linux.")
            approval, root = receiver_policy()
            receipt = receive(sys.stdin.buffer, approval, root, HOST_MACHINES.get(platform.machine()), receiver_policy)
            print(json.dumps(receipt, separators=(",", ":")))
        return 0
    except ShippingError as error:
        print(str(error), file=sys.stderr)
    except (OSError, TypeError, ValueError, KeyError, RecursionError, zipfile.BadZipFile, RuntimeError):
        print("Could not verify the Celestia Shipping transfer.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
