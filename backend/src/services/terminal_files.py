"""Bounded file exchanges over a managed interactive SSH connection."""
import base64
from dataclasses import dataclass
import json
import re
import shlex
from threading import Timer

from src.services.terminal_gateway import InteractiveShell, ParamikoShell

LIMIT = 512 * 1024
NAME = r"[A-Za-z0-9_\u4e00-\u9fff][A-Za-z0-9_.\u4e00-\u9fff-]{0,127}"
ID = r"[A-Za-z0-9_-]{1,64}"


@dataclass(frozen=True)
class FileOperation:
    request_id: str
    name: str
    data: bytes | None


def parse(message: dict[str, object]) -> FileOperation:
    direction, name, uid = (message.get(key) for key in ("direction", "name", "id"))
    if not isinstance(uid, str) or not re.fullmatch(ID, uid):
        raise ValueError("请求编号无效")
    if not isinstance(name, str) or not re.fullmatch(NAME, name) or len(name.encode()) > 240:
        raise ValueError("请使用单个普通文件名，不含路径、空格或隐藏文件")
    common = {"direction", "id", "type", "name"}
    if direction == "download" and set(message) == common:
        return FileOperation(uid, name, None)
    data = message.get("data")
    if direction != "upload" or set(message) != common | {"data"} or not isinstance(data, str):
        raise ValueError("文件请求无效")
    if len(data) > 4 * ((LIMIT + 2) // 3):
        raise ValueError("文件超过 512 KiB")
    try:
        binary = base64.b64decode(data, validate=True)
    except ValueError as error:
        raise ValueError("文件编码无效") from error
    if len(binary) > LIMIT:
        raise ValueError("文件超过 512 KiB")
    return FileOperation(uid, name, binary)


# The command is constant. Path, file name and bytes are never interpolated in shell text.
HELPER = r'''
import json, os, re, stat, sys
limit = 524288
def run():
    folder, name, size = json.loads(sys.stdin.buffer.readline(2048))
    if not re.fullmatch(r"[A-Za-z0-9_\u4e00-\u9fff][A-Za-z0-9_.\u4e00-\u9fff-]{0,127}", name):
        return b"DENIED"
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    directory = os.open("/", flags)
    for part in folder.split("/")[1:]:
        if part in ("", ".", ".."):
            return b"DENIED"
        directory = os.open(part, flags, dir_fd=directory)
    attr = os.fstat(directory)
    if attr.st_uid != os.geteuid() or attr.st_mode & 0o077:
        return b"DIRECTORY"
    if size == -1:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as source:
            attr = os.fstat(fd)
            if not stat.S_ISREG(attr.st_mode) or attr.st_nlink != 1 or attr.st_uid != os.geteuid():
                return b"DENIED"
            if attr.st_size > limit:
                return b"LARGE"
            data = source.read(limit + 1)
            if len(data) != attr.st_size or os.fstat(fd).st_mtime_ns != attr.st_mtime_ns:
                return b"CHANGED"
            return b"OK" + data
    if not 0 <= size <= limit:
        return b"LARGE"
    data = sys.stdin.buffer.read(limit + 1)
    if len(data) != size:
        return b"CHANGED"
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
    with os.fdopen(fd, "wb") as dest:
        dest.write(data)
        dest.flush()
        os.fsync(fd)
    return b"OK"
try:
    sys.stdout.buffer.write(run())
except FileExistsError:
    sys.stdout.buffer.write(b"EXISTS")
except FileNotFoundError:
    sys.stdout.buffer.write(b"MISSING")
except OSError:
    sys.stdout.buffer.write(b"DENIED")
'''
COMMAND = "/usr/bin/python3 -I -B -c " + shlex.quote(HELPER)
ERRORS = {
    b"EXISTS": "同名文件已存在，请更换文件名",
    b"MISSING": "未找到指定文件或传输目录",
    b"DIRECTORY": "目录须归登录用户独占，权限为 0700",
    b"LARGE": "文件超过 512 KiB",
    b"CHANGED": "传输期间文件已变化，请核对",
    b"DENIED": "文件类型或权限不符合要求，请核对目标目录",
}


def encode(folder: str, operation: FileOperation) -> bytes:
    size = -1 if operation.data is None else len(operation.data)
    header = json.dumps([folder, operation.name, size]).encode("ascii")
    return header + b"\n" + (operation.data or b"")


def exchange(shell: InteractiveShell, folder: str, operation: FileOperation) -> bytes:
    if not isinstance(shell, ParamikoShell):
        raise ValueError("当前会话不提供文件传输")
    channel = shell.file_channel()
    timer = Timer(15, channel.close)
    timer.start()
    try:
        channel.settimeout(8)
        channel.exec_command(COMMAND)
        channel.sendall(encode(folder, operation))
        channel.shutdown_write()
        response = bytearray()
        while len(response) <= LIMIT + 2:
            part = channel.recv(65536)
            if not part:
                break
            response.extend(part)
        if len(response) > LIMIT + 2 or channel.recv_exit_status() != 0:
            raise OSError("传输结果未知")
        if not response.startswith(b"OK"):
            raise ValueError(ERRORS.get(bytes(response), "文件传输未确认，请核对目标"))
        if operation.data is not None and len(response) != 2:
            raise OSError("传输结果未知")
        return bytes(response[2:])
    finally:
        timer.cancel()
        channel.close()
