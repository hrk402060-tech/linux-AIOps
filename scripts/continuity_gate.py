"""Local authority for cooperating site adapters: one durable writer grant per ingress."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import http.client
import json
import os
from pathlib import Path
import socket
import stat
import tempfile
from threading import Timer
import time
from uuid import uuid4

from continuity_contract import Object, count, encode, fields, identifier, require, unique
from continuity_volume_media import regular, sync


def private(path: Path) -> None:
    regular(path)
    info = path.stat()
    require(info.st_uid == os.geteuid() and stat.S_ISDIR(info.st_mode) and not info.st_mode & 0o077,
            "private gateway directory required")


@contextmanager
def exclusive(root: Path, timeout: float = 0) -> Iterator[None]:
    import fcntl
    private(root)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(.02)
        yield
    finally:
        os.close(fd)


def owner(root: Path) -> Object:
    private(root)
    path = root / "owner.json"
    regular(path)
    info = path.stat()
    require(stat.S_ISREG(info.st_mode) and info.st_size <= 1024 and info.st_nlink == 1, "invalid owner")
    value = json.loads(path.read_bytes(), object_pairs_hook=unique)
    fields(value, "site generation checkpoint active")
    identifier(value["site"])
    count(value["generation"], 2**31 - 1)
    require(type(value["checkpoint"]) is int and 0 <= value["checkpoint"] < 2**63, "invalid write checkpoint")
    require(type(value["active"]) is bool, "invalid grant")
    return value


def persist(root: Path, value: Object) -> None:
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as stream:
        temp = Path(stream.name)
        stream.write(encode(value))
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, root / "owner.json")
    sync(root)
    require(owner(root) == value, "write grant not confirmed")


def route(root: Path, site: str) -> None:
    tmp = root / (".switch-" + uuid4().hex)
    tmp.symlink_to(identifier(site) + ".sock")
    os.replace(tmp, root / "active.sock")
    sync(root)


def initialize(root: Path, site: str) -> None:
    identifier(site)
    regular(root.parent)
    require(not root.parent.stat().st_mode & 0o022, "insecure authority directory")
    root.mkdir(mode=0o700)
    sync(root.parent)
    with exclusive(root):
        route(root, site)
        persist(root, {"site": site, "generation": 1, "checkpoint": 0, "active": True})


def grant(root: Path, site: str, generation: int) -> Object:
    value = owner(root)
    require(value["active"] and value["site"] == site and value["generation"] == generation
            and os.readlink(root / "active.sock") == identifier(site) + ".sock", "site fenced")
    return value


@contextmanager
def writer(root: Path, site: str, generation: int) -> Iterator[int]:
    """The adapter keeps this lock until its durable local transaction has completed."""
    with exclusive(root, 15):
        value = grant(root, site, generation)
        # Advance before admitting a write. Even a crash before commit invalidates old takeover plans.
        require(value["checkpoint"] < 2**63 - 1, "checkpoint exhausted")
        value["checkpoint"] += 1
        persist(root, value)
        yield value["checkpoint"]


def _expire(client: socket.socket) -> None:
    try:
        client.shutdown(socket.SHUT_RDWR)
    except OSError:
        client.close()


def health(path: Path) -> tuple[int, Object]:
    info = path.stat()
    require(stat.S_ISSOCK(info.st_mode) and info.st_uid == os.geteuid(), "untrusted endpoint")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(3)
        client.connect(str(path))
        timer = Timer(3, _expire, args=(client,))
        timer.start()
        try:
            client.sendall(b"GET /continuity/v1/ready HTTP/1.0\r\nHost: localhost\r\nConnection: close\r\n\r\n")
            with http.client.HTTPResponse(client) as response:
                response.begin()
                require(response.status in (200, 503) and response.length is not None
                        and 0 < response.length <= 4096, "invalid health response")
                payload = json.loads(response.read(), object_pairs_hook=unique)
                fields(payload, "site cluster_uid recovery_batch checkpoint marker_sha256")
                return response.status, payload
        except http.client.HTTPException as exc:
            raise ValueError("invalid health response") from exc
        finally:
            timer.cancel()
