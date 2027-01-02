"""Bounded local QMP transport. Never retries a submitted command."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import stat
import struct
import time
from typing import BinaryIO, Iterator
from uuid import uuid4

from continuity_contract import Object, require, unique
from continuity_volume_media import regular


class Monitor:
    def __init__(self, client: socket.socket, stream: BinaryIO, deadline: float) -> None:
        self.client, self.stream, self.deadline = client, stream, deadline
        require("QMP" in self.read(), "invalid QMP greeting")
        self.call("qmp_capabilities")

    def read(self) -> Object:
        left = self.deadline - time.monotonic()
        require(left > 0, "QMP timeout")
        self.client.settimeout(min(10, left))
        data = self.stream.readline(1024 * 1024)
        require(data.endswith(b"\n"), "missing QMP reply")
        value = json.loads(data, object_pairs_hook=unique)
        require(isinstance(value, dict), "invalid QMP reply")
        if value.get("event") in {"STOP", "RESET", "SHUTDOWN", "BLOCK_IO_ERROR", "BLOCK_JOB_ERROR"}:
            raise RuntimeError("guest or mirror incident")
        return value

    def call(self, cmd: str, **args: object) -> object:
        key = uuid4().hex
        require(time.monotonic() < self.deadline, "QMP timeout")
        self.client.sendall(json.dumps({"execute": cmd, "arguments": args, "id": key}).encode() + b"\n")
        for _ in range(512):
            msg = self.read()
            if "event" in msg:
                continue
            require(msg.get("id") == key and "return" in msg, "unexpected QMP result")
            return msg["return"]
        raise RuntimeError("QMP event overflow")


@contextmanager
def open_monitor(plan: Object, deadline: float) -> Iterator[Monitor]:
    path = Path(plan["qmp"])
    regular(path)
    info = path.stat()
    require(stat.S_ISSOCK(info.st_mode) and info.st_uid == os.geteuid() and not path.parent.stat().st_mode & 0o022,
            "untrusted local monitor")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(5)
        client.connect(str(path))
        pid, user, _ = struct.unpack("3i", client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        require(pid == plan["pid"] and user == os.geteuid(), "QEMU owner mismatch")
        with client.makefile("rb") as stream:
            yield Monitor(client, stream, deadline)
