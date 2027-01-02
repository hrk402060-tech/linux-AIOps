"""Disconnected Linux SSH2 transfer and independent SFTP readback of a disposable file."""
import base64
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
from threading import Event, Thread
from typing import Iterator

import paramiko

from src.services import terminal_exchange as files
from src.services.terminal_exchange_helper import COMMAND, HELPER
from src.services.terminal_gateway import ParamikoShell

ROOT = Path("/srv/exchange/ops")
SAMPLE = "报告.bin"
TOKEN = secrets.token_urlsafe(32)
KEY = paramiko.RSAKey.generate(2048)


class Readback(paramiko.SFTPServerInterface):
    def open(self, path: str, flags: int, attr: paramiko.SFTPAttributes) -> paramiko.SFTPHandle | int:
        if path != "/result" or flags & (os.O_RDWR | os.O_WRONLY | os.O_TRUNC | os.O_CREAT):
            return paramiko.SFTP_PERMISSION_DENIED
        handle = paramiko.SFTPHandle(flags)
        handle.readfile = (ROOT / SAMPLE).open("rb")
        return handle


class Service(paramiko.ServerInterface):
    def __init__(self) -> None:
        self.errors: list[str] = []

    def check_auth_password(self, username: str, password: str) -> int:
        if username == "fixture" and secrets.compare_digest(TOKEN, password):
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    def check_channel_request(self, kind: str, chanid: int) -> int:
        return paramiko.OPEN_SUCCEEDED if kind == "session" else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    def check_channel_shell_request(self, channel: paramiko.Channel) -> bool:
        return True

    def check_channel_exec_request(self, channel: paramiko.Channel, command: bytes) -> bool:
        if command != COMMAND.encode():
            return False
        Thread(target=self.exec_helper, args=(channel,), daemon=True).start()
        return True

    def exec_helper(self, channel: paramiko.Channel) -> None:
        try:
            body = channel.makefile("rb").read()
            reply = subprocess.run([sys.executable, "-I", "-B", "-c", HELPER],
                                   input=body, capture_output=True, timeout=25, check=True)
            channel.sendall(reply.stdout)
            channel.send_exit_status(0)
        except Exception as error:
            self.errors.append(type(error).__name__)
        finally:
            channel.close()


@contextmanager
def remote() -> Iterator[tuple[ParamikoShell, paramiko.SSHClient]]:
    service = Service()
    ready = Event()
    stop = Event()
    with socket.socket() as listen:
        listen.bind(("127.0.0.1", 0))
        listen.listen(1)
        listen.settimeout(12)
        port = listen.getsockname()[1]

        def serve() -> None:
            ready.set()
            conn, _ = listen.accept()
            with paramiko.Transport(conn) as server:
                server.add_server_key(KEY)
                server.set_subsystem_handler("sftp", paramiko.SFTPServer, Readback)
                server.start_server(server=service)
                keep = []
                while server.is_active() and not stop.is_set():
                    channel = server.accept(0.1)
                    if channel is not None:
                        keep.append(channel)

        worker = Thread(target=serve, daemon=True)
        worker.start()
        assert ready.wait(10)
        with paramiko.SSHClient() as client:
            client.get_host_keys().add(f"[127.0.0.1]:{port}", KEY.get_name(), KEY)
            client.connect("127.0.0.1", port, "fixture", TOKEN, timeout=10, banner_timeout=10,
                           auth_timeout=10, allow_agent=False, look_for_keys=False)
            channel = client.get_transport().open_session(timeout=8)
            channel.invoke_shell()
            yield ParamikoShell(client, channel), client
            stop.set()
        worker.join(3)
        assert not service.errors, service.errors


def transfer(shell: ParamikoShell, action: str, **details: object) -> dict:
    op = files.parse({"id": "t", "type": "file", "direction": "blocks", "action": action, **details})
    if "digest" in op:
        op["stage"] = files.stage_id("qa", "lab", "pin", op)
    return files.exchange(shell, str(ROOT), op)


def denied(shell: ParamikoShell, action: str, **details: object) -> None:
    try:
        transfer(shell, action, **details)
    except ValueError:
        return
    raise AssertionError("expected a rejection")


def main() -> None:
    if (not __debug__ or os.geteuid() == 0 or not Path("/.dockerenv").is_file() or any(ROOT.iterdir())
            or os.listdir("/sys/class/net") != ["lo"] or not os.statvfs("/").f_flag & os.ST_RDONLY):
        raise SystemExit("requires an empty, disconnected Linux test container as non-root")
    data = secrets.token_bytes(4 * files.BLOCK + 179)
    name = {"name": SAMPLE, "size": len(data), "digest": hashlib.sha256(data).hexdigest()}
    first = {"offset": 0, "stamp": "new", "data": base64.b64encode(data[:files.BLOCK]).decode()}
    with remote() as (shell, _):
        assert transfer(shell, "status", **name)["offset"] == 0
        assert transfer(shell, "put", **name, **first)["offset"] == files.BLOCK
        assert transfer(shell, "list", page=1)["total"] == 0
    with remote() as (shell, client):
        denied(shell, "put", **name, **first)
        state = transfer(shell, "status", **name)
        assert state["digest"] == hashlib.sha256(data[:files.BLOCK]).hexdigest()
        while state["offset"] < len(data):
            offset = state["offset"]
            segment = base64.b64encode(data[offset:offset+files.BLOCK]).decode()
            state = transfer(shell, "put", **name, stamp=state["stamp"], offset=offset, data=segment)
        assert transfer(shell, "commit", **name, stamp=state["stamp"])["complete"]
        assert transfer(shell, "status", **name)["complete"]
        denied(shell, "status", **{**name, "digest": "0" * 64})
        with client.open_sftp() as sftp, sftp.open("/result", "rb") as source:
            assert source.read() == data
        stat = transfer(shell, "stat", name=SAMPLE)
        assert stat["digest"] == name["digest"]
        start = transfer(shell, "get", name=SAMPLE, offset=0, stamp=stat["stamp"])
    with remote() as (shell, _):
        body = bytearray(base64.b64decode(start["data"]))
        while len(body) < len(data):
            part = transfer(shell, "get", name=SAMPLE, stamp=stat["stamp"], offset=len(body))
            body.extend(base64.b64decode(part["data"]))
        assert body == data
        for item in ("alias", "linked"):
            path = ROOT / item
            if item == "alias":
                path.hardlink_to(ROOT / SAMPLE)
            else:
                path.symlink_to(ROOT / SAMPLE)
            denied(shell, "stat", name=item)
            path.unlink()
        assert transfer(shell, "list", page=1)["entries"] == [{"name": SAMPLE, "size": len(data)}]
        (ROOT / SAMPLE).write_bytes(b"changed")
        denied(shell, "get", name=SAMPLE, stamp=stat["stamp"], offset=0)
    print("SSH2/SFTP_OK", len(data), "5 chunks, 3 SSH sessions, upload+download resumed, overwrite/links/drift rejected")


if __name__ == "__main__":
    main()
