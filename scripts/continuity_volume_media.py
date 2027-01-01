"""Bounded, deterministic stream for a single quiesced data/ tree on a Linux filesystem."""
from __future__ import annotations

import ctypes
from hashlib import file_digest, sha256
import os
from pathlib import Path
import stat
from struct import Struct
import tempfile
from typing import BinaryIO

from continuity_contract import Object, pattern, require

MAGIC = b"offline-files-v1\n"
HEADER = Struct("!cHQ")
MAX_ENTRIES = 100_000
MAX_BYTES = 64 * 1024**3
CHUNK = 1024 * 1024


def validate_name(name: str) -> None:
    parts = name.split("/")
    require(1 <= len(parts) <= 32 and len(name.encode()) <= 2048, "excessive path depth or length")
    for part in parts:
        require(part not in {"", ".", ".."} and len(part.encode()) <= 255 and part.isprintable()
                and not set("\\:").intersection(part), "unsafe entry")


def regular(path: Path) -> None:
    require(path.is_absolute() and path.resolve(strict=True) == path, "linked or relative path")


def sync(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def publish(staged: Path, final: Path) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    require(hasattr(libc, "renameat2"), "Linux renameat2 required")
    if libc.renameat2(-100, os.fsencode(staged), -100, os.fsencode(final), 1):
        raise OSError(ctypes.get_errno(), "exclusive publication failed")
    sync(final.parent)


def fingerprint(info: os.stat_result) -> tuple[int, ...]:
    return info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns, info.st_size, info.st_nlink


class Tree:
    def __init__(self, out: BinaryIO | None = None) -> None:
        self.out = out
        self.digest = sha256()
        self.counts = {"files": 0, "directories": 0, "bytes": 0}

    def update(self, block: bytes) -> None:
        self.digest.update(block)
        if self.out is not None:
            self.out.write(block)

    def visit(self, fd: int, path: str, info: os.stat_result) -> None:
        validate_name(path)
        directory = stat.S_ISDIR(info.st_mode)
        require(directory or stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "unsupported entry")
        length = 0 if directory else info.st_size
        self.counts["directories" if directory else "files"] += 1
        self.counts["bytes"] += length
        require(self.counts["bytes"] <= MAX_BYTES and self.counts["files"] + self.counts["directories"] <= MAX_ENTRIES,
                "volume exceeds limits")
        self.update(HEADER.pack(b"D" if directory else b"F", len(path.encode()), length) + path.encode())
        if directory:
            self.walk(fd, path + "/")
        else:
            while length:
                block = os.read(fd, min(length, CHUNK))
                require(bool(block), "truncated file")
                self.update(block)
                length -= len(block)
        require(fingerprint(os.fstat(fd)) == fingerprint(info), "source changed while reading")

    def walk(self, fd: int, prefix: str) -> None:
        parent = os.fstat(fd)
        names = []
        with os.scandir(fd) as entries:
            for entry in entries:
                require(len(names) < MAX_ENTRIES, "too many entries")
                names.append(entry.name)
        for name in sorted(names):
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            require(info.st_dev == parent.st_dev and (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)),
                    "nested filesystem or non-file")
            child = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            try:
                require(fingerprint(os.fstat(child)) == fingerprint(info), "entry was replaced")
                self.visit(child, prefix + name, info)
            finally:
                os.close(child)
        require(fingerprint(os.fstat(fd)) == fingerprint(parent), "directory changed")


def inventory(payload: Path, out: BinaryIO | None = None) -> Object:
    regular(payload)
    tree = Tree(out)
    fd = os.open(payload, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    try:
        tree.walk(fd, "")
    finally:
        os.close(fd)
    require(tree.counts["files"] > 0, "empty dataset")
    return {**tree.counts, "content_sha256": tree.digest.hexdigest()}


def inspect_source(root: Path, out: BinaryIO | None = None) -> Object:
    regular(root)
    require(os.listdir(root) == ["data"], "expected an isolated data directory")
    return inventory(root / "data", out)


def prefix(pin: str) -> bytes:
    pattern(pin, "[a-f0-9]{64}")
    return MAGIC + bytes.fromhex(pin)


def export_file(root: Path, archive: Path, pin: str, allowed: Object) -> str:
    regular(archive.parent)
    require(not archive.is_relative_to(root) and not os.path.lexists(archive), "unsafe archive destination")
    with tempfile.TemporaryDirectory(dir=archive.parent) as tmp:
        staged = Path(tmp) / "archive.bin"
        with staged.open("x+b") as output:
            os.fchmod(output.fileno(), 0o600)
            output.write(prefix(pin))
            require(inspect_source(root, output) == allowed == inspect_source(root), "source differs from approval")
            output.flush()
            os.fsync(output.fileno())
            output.seek(0)
            sha = file_digest(output, "sha256").hexdigest()
        publish(staged, archive)
    return sha


def copy_file(stream: BinaryIO, path: Path, size: int) -> None:
    with path.open("xb") as output:
        os.fchmod(output.fileno(), 0o600)
        while size:
            block = stream.read(min(size, CHUNK))
            require(bool(block), "truncated payload")
            output.write(block)
            size -= len(block)
        output.flush()
        os.fsync(output.fileno())


def unpack(stream: BinaryIO, staged: Path, allowed: Object) -> None:
    remaining = allowed["bytes"]
    directories = [staged]
    count = allowed["files"] + allowed["directories"]
    require(0 < count <= MAX_ENTRIES and 0 <= remaining <= MAX_BYTES, "invalid limits")
    for _ in range(count):
        header = stream.read(HEADER.size)
        require(len(header) == HEADER.size, "truncated header")
        kind, length, size = HEADER.unpack(header)
        require(1 <= length <= 2048 and size <= remaining, "invalid entry size")
        encoded = stream.read(length)
        require(len(encoded) == length, "truncated entry")
        name = encoded.decode("utf8")
        validate_name(name)
        path = staged / name
        require(path.parent.resolve(strict=True) == path.parent, "untrusted directory")
        if kind == b"D":
            require(size == 0, "invalid directory")
            path.mkdir(mode=0o700)
            directories.append(path)
        else:
            require(kind == b"F", "unknown entry")
            copy_file(stream, path, size)
            remaining -= size
    require(remaining == 0 and not stream.read(1), "extra or missing data")
    for directory in reversed(directories):
        sync(directory)


def import_file(root: Path, archive: Path, expected: str, pin: str, allowed: Object) -> None:
    regular(root)
    regular(archive)
    pattern(expected, "[a-f0-9]{64}")
    require(not os.listdir(root) and not archive.is_relative_to(root), "destination is not empty")
    with os.fdopen(os.open(archive, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as stream:
        info = os.fstat(stream.fileno())
        ceiling = len(prefix(pin)) + allowed["bytes"] + (allowed["files"] + allowed["directories"]) * (HEADER.size + 2048)
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= ceiling, "invalid archive")
        require(file_digest(stream, "sha256").hexdigest() == expected, "incorrect media digest")
        stream.seek(0)
        require(stream.read(len(prefix(pin))) == prefix(pin), "incorrect manifest")
        with tempfile.TemporaryDirectory(dir=root, prefix=".incoming-") as folder:
            staged = Path(folder)
            unpack(stream, staged, allowed)
            require(fingerprint(os.fstat(stream.fileno())) == fingerprint(info), "media changed")
            require(inventory(staged) == allowed, "restored data differs from approval")
            require(os.listdir(root) == [staged.name], "target changed during import")
            publish(staged, root / "data")
