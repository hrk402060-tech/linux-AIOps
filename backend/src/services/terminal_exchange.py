"""One bounded SSH exchange per authenticated WebSocket request."""
import asyncio
import base64
import hashlib
import json
import re
from threading import Timer

import paramiko
from sqlalchemy.orm import Session

from src.auth import AuthPrincipal
from src.services import terminal_files, terminal_gateway, terminal_managed
from src.services.terminal_exchange_helper import COMMAND

MAXIMUM = 128 * 1024 * 1024
BLOCK = terminal_files.LIMIT
DIGEST = r"[a-f0-9]{64}"
SCHEMAS = {
    "hash": {"size", "offset", "data"}, "list": {"page"}, "stat": {"name"},
    "get": {"name", "stamp", "offset"}, "status": {"name", "size", "digest"},
    "put": {"name", "size", "digest", "stamp", "offset", "data"},
    "commit": {"name", "size", "digest", "stamp"},
}
PROBLEMS = {
    "CONFLICT": "已有传输或文件冲突，请核对断点后再操作",
    "MISSING": "找不到文件或传输目录",
    "DIRECTORY": "请检查传输目录及上级目录的属主和权限",
    "FULL": "专用目录超过 4096 项，请联系管理员整理",
    "CHANGED": "文件或断点发生变化，请重新核对",
    "EXISTS": "同名文件已存在且内容不符，不允许覆盖",
    "DENIED": "文件权限、类型或系统环境不符合要求，请核对远端目录",
}


def _number(value: object, low: int, high: int) -> bool:
    return type(value) is int and low <= value <= high


def _name(value: object) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(terminal_files.NAME, value)) and len(value.encode()) <= 240


def parse(message: dict) -> dict:
    action = message.get("action")
    uid = message.get("id")
    if (not isinstance(uid, str) or not re.fullmatch(terminal_files.ID, uid) or message.get("type") != "file"
            or message.get("direction") != "blocks" or not isinstance(action, str) or action not in SCHEMAS
            or set(message) != SCHEMAS[action] | {"type", "direction", "id", "action"}):
        raise ValueError("文件分块请求无效")
    op = {k: message[k] for k in SCHEMAS[action] | {"action"}}
    for key in ("digest", "stamp"):
        if key in op and not (key == "stamp" and op[key] == "new" and action in {"put", "commit"}):
            if not isinstance(op[key], str) or not re.fullmatch(DIGEST, op[key]):
                raise ValueError("文件摘要或版本无效")
    if "name" in op and not _name(op["name"]):
        raise ValueError("请使用专用目录内的单个普通文件名")
    if "page" in op and not _number(op["page"], 1, 205):
        raise ValueError("目录页码无效")
    if not _number(op.get("size", 0), 0, MAXIMUM) or not _number(op.get("offset", 0), 0, MAXIMUM):
        raise ValueError("单文件上限为 128 MiB")
    if "data" in op:
        if not isinstance(op["data"], str) or len(op["data"]) > 4 * ((BLOCK + 2) // 3):
            raise ValueError("文件分块过大")
        try:
            data = base64.b64decode(op["data"], validate=True)
        except ValueError as exc:
            raise ValueError("分块编码无效") from exc
        if (len(data) > BLOCK or op["offset"] + len(data) > op["size"]
                or not data and (op["size"] or action != "hash")):
            raise ValueError("分块长度不符合文件大小")
        if action == "put":
            op["chunk"] = hashlib.sha256(data).hexdigest()
        else:
            op["data"] = data
    return op


class HashStream:
    """Hash browser bytes in memory where WebCrypto is unavailable. No files or DB content."""
    def __init__(self) -> None:
        self.offset = 0
        self.size = 0
        self.hash = hashlib.sha256()

    def append(self, op: dict) -> dict:
        if op["offset"] == 0:
            self.offset, self.size, self.hash = 0, op["size"], hashlib.sha256()
        if op["offset"] != self.offset or op["size"] != self.size:
            raise ValueError("摘要计算已中断，请重新核验文件")
        self.hash.update(op["data"])
        self.offset += len(op["data"])
        if self.offset == self.size:
            result = {"offset": self.size, "digest": self.hash.hexdigest()}
            self.__init__()
            return result
        return {"offset": self.offset}


def stage_id(user: str, asset: str, pin: str, op: dict) -> str:
    parts = [user, asset, pin, op["name"], op["size"], op["digest"]]
    return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()


def _verify(reply: dict, op: dict) -> dict:
    invalid = ValueError("文件响应异常，请核对断点")
    action = op["action"]
    if not isinstance(reply, dict):
        raise invalid
    if action == "list":
        entries = reply.get("entries")
        if (not _number(reply.get("total"), 0, 4096) or not isinstance(entries, list) or len(entries) > 20
                or any(not isinstance(row, dict) or set(row) != {"name", "size"} or not _name(row["name"])
                       or not _number(row["size"], 0, MAXIMUM) for row in entries)):
            raise invalid
        return {"entries": entries, "total": reply["total"]}
    if action == "stat" and not _number(reply.get("size"), 0, MAXIMUM):
        raise invalid
    if action != "stat" and not _number(reply.get("offset"), 0, op.get("size", MAXIMUM)):
        raise invalid
    if action in {"stat", "status", "commit"} and not re.fullmatch(DIGEST, str(reply.get("digest"))):
        raise invalid
    if action == "commit" or reply.get("complete"):
        if (action not in {"commit", "status"} or reply.get("complete") is not True
                or reply.get("digest") != op["digest"] or reply["offset"] != op["size"]):
            raise invalid
    elif not (action == "status" and reply.get("stamp") == "new" and reply["offset"] == 0):
        if not re.fullmatch(DIGEST, str(reply.get("stamp"))):
            raise invalid
    if action == "get":
        body = reply.get("data")
        if not isinstance(body, str) or reply["stamp"] != op["stamp"]:
            raise invalid
        content = base64.b64decode(body, validate=True)
        if not 0 < len(content) <= BLOCK or op["offset"] + len(content) != reply["offset"]:
            raise invalid
    if action == "put" and reply["offset"] != op["offset"] + len(base64.b64decode(op["data"])):
        raise invalid
    return {key: value for key, value in reply.items() if key in {"stamp", "digest", "offset", "complete", "size", "data"}}


def exchange(shell: terminal_gateway.InteractiveShell, folder: str, op: dict) -> dict:
    if not isinstance(shell, terminal_gateway.ParamikoShell):
        raise ValueError("当前会话不提供文件传输")
    channel = shell.file_channel()
    timer = Timer(35, channel.close)
    timer.start()
    try:
        channel.settimeout(30)
        channel.exec_command(COMMAND)
        channel.sendall(json.dumps([folder, op], separators=(",", ":")).encode())
        channel.shutdown_write()
        response = bytearray()
        while len(response) <= 702000:
            part = channel.recv(65536)
            if not part:
                break
            response.extend(part)
        if len(response) > 702000 or channel.recv_exit_status() != 0:
            raise OSError("文件传输未确认")
        text = response.decode().strip()
        if text in PROBLEMS:
            raise ValueError(PROBLEMS[text])
        return _verify(json.loads(text), op)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise OSError("文件响应未确认") from exc
    finally:
        timer.cancel()
        channel.close()


async def transfer(
    session: Session, session_id: str, principal: AuthPrincipal, asset_id: str, route: terminal_managed.Route,
    stream: HashStream, shell: terminal_gateway.InteractiveShell, message: dict,
) -> dict:
    uid = str(message.get("id", ""))[:64]
    error = {"type": "file_error", "id": uid}
    if not route.directory or not principal.user_id or principal.auth_type != "session":
        return {**error, "message": "当前会话不提供文件传输"}
    try:
        op = parse(message)
        action = op["action"]
        if action == "hash":
            result = stream.append(op)
            return {"type": "file_block", "id": uid, "result": result}
    except ValueError as exc:
        terminal_managed.audit(session, principal, session_id, "file_rejected")
        return {**error, "message": str(exc)}
    if action in {"status", "put", "commit"}:
        op["stage"] = stage_id(principal.user_id, asset_id, route.model_dump_json(), op)
    terminal_managed.audit(session, principal, session_id, f"file_{action}_start")
    try:
        result = await asyncio.to_thread(exchange, shell, route.directory, op)
    except ValueError as exc:
        terminal_managed.audit(session, principal, session_id, f"file_{action}_failed")
        return {**error, "message": str(exc)}
    except (EOFError, OSError, paramiko.SSHException):
        terminal_managed.audit(session, principal, session_id, f"file_{action}_unknown")
        return {**error, "message": "连接中断，结果未确认，请重新连接后核对断点"}
    size = result["offset"] - op["offset"] if action in {"get", "put"} else op.get("size", result.get("size", 0))
    terminal_managed.audit(session, principal, session_id, f"file_{action}", size)
    return {"type": "file_block", "id": uid, "result": result}
