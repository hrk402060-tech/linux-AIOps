"""Pre-copy writable trees, then reconcile blocks into a private candidate after fencing."""
from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
import os
from pathlib import Path
import stat

from continuity_contract import Object, digest, require
from continuity_volume_media import (
    CHUNK, MAX_BYTES, MAX_ENTRIES, fingerprint, inspect_source, inventory, publish, regular, sync, validate_name,
)


def walk(fd: int, prefix: str, online: bool, counts: list[int]) -> Iterator[tuple[str, int, os.stat_result]]:
    parent = os.fstat(fd)
    with os.scandir(fd) as entries:
        for entry in entries:
            key = prefix + entry.name
            validate_name(key)
            try:
                info = os.stat(entry.name, dir_fd=fd, follow_symlinks=False)
                directory = stat.S_ISDIR(info.st_mode)
                require(info.st_dev == parent.st_dev and (directory or stat.S_ISREG(info.st_mode) and info.st_nlink == 1),
                        "unsupported source entry")
                child = os.open(entry.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            except FileNotFoundError:
                if online:
                    continue  # Deletion during pre-copy is reconciled after stopping the writer.
                raise
            try:
                current = os.fstat(child)
                require((current.st_dev, current.st_ino) == (info.st_dev, info.st_ino), "source replaced")
                counts[0] += 1
                counts[1] += 0 if directory else current.st_size
                require(counts[0] <= MAX_ENTRIES and counts[1] <= MAX_BYTES, "volume exceeds limits")
                yield key, child, current
                if directory:
                    yield from walk(child, key + "/", online, counts)
                require(online or fingerprint(current) == fingerprint(os.fstat(child)), "source changed after stop")
            finally:
                os.close(child)
    require(online or fingerprint(parent) == fingerprint(os.fstat(fd)), "source tree changed after stop")


def scan(root: Path, online: bool) -> Iterator[tuple[str, int, os.stat_result]]:
    regular(root)
    require(os.listdir(root) == ["data"], "expected only data directory")
    fd = os.open(root / "data", os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        require(os.fstat(fd).st_dev == root.stat().st_dev, "nested volume")
        yield from walk(fd, "", online, [0, 0])
    finally:
        os.close(fd)


def reconcile(src: int, dst: int, length: int, online: bool) -> int:
    position = written = 0
    while position < length:
        block = os.read(src, min(CHUNK, length - position))
        if not block:
            require(online, "truncated source after stop")
            break
        if online or os.pread(dst, len(block), position) != block:
            require(os.pwrite(dst, block, position) == len(block), "short volume write")
            written += len(block)
        position += len(block)
    os.ftruncate(dst, position)
    os.fsync(dst)
    return written


@dataclass
class Transfer:
    source: Path
    target: Path
    batch: str
    cache: dict[str, tuple[int, ...]] = field(default_factory=dict)
    copied: int = 0
    delta: int = 0
    expected: Object = field(default_factory=dict)

    @property
    def stage(self) -> Path:
        return self.target / (".incoming-" + self.batch)

    def transfer_file(self, key: str, source: int, length: int, online: bool) -> None:
        token = digest(key.encode())
        blob = self.stage / token
        prior = self.cache.pop(token, None)
        flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
        if prior is None:
            flags |= os.O_CREAT | os.O_EXCL
        fd = os.open(blob, flags, 0o600)
        try:
            require(prior is None or fingerprint(os.fstat(fd)) == prior, "staging file replaced")
            written = reconcile(source, fd, length, online)
            if online:
                self.copied += written
                self.cache[token] = fingerprint(os.fstat(fd))
            else:
                self.delta += written
        finally:
            os.close(fd)
        if not online:
            publish(blob, self.stage / "data" / key)

    def precopy(self) -> None:
        require(not os.listdir(self.target), "target occupied")
        self.stage.mkdir(mode=0o700)
        sync(self.target)
        for key, fd, info in scan(self.source, True):
            if stat.S_ISREG(info.st_mode):
                self.transfer_file(key, fd, info.st_size, True)
        sync(self.stage)

    def catch_up(self) -> None:
        regular(self.stage)
        payload = self.stage / "data"
        payload.mkdir(mode=0o700)
        directories = [payload]
        for key, fd, info in scan(self.source, False):
            if stat.S_ISDIR(info.st_mode):
                (payload / key).mkdir(mode=0o700)
                directories.append(payload / key)
            else:
                self.transfer_file(key, fd, info.st_size, False)
        # Remove only known private pre-copy files that disappeared from the source.
        for token, signature in self.cache.items():
            blob = self.stage / token
            require(fingerprint(blob.lstat()) == signature, "staging drift")
            blob.unlink()
        for directory in reversed(directories):
            sync(directory)
        sync(self.stage)
        self.expected = inspect_source(self.source)
        require(inventory(payload) == self.expected, "candidate inventory mismatch")

    def promote(self) -> None:
        require(os.listdir(self.target) == [self.stage.name] and os.listdir(self.stage) == ["data"], "target changed")
        publish(self.stage / "data", self.target / "data")
        self.stage.rmdir()
        sync(self.target)

    def verify(self) -> Object:
        require(inspect_source(self.source) == self.expected == inspect_source(self.target), "final inventory drift")
        return {**self.expected, "precopy_bytes": self.copied, "delta_bytes": self.delta}
