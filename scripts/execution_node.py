#!/usr/bin/env python3
"""Independent Linux execution node. Standard library only. No inbound ports."""
import argparse
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import stat
import subprocess
import sys
from threading import Event
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener

Call = Callable[[str, dict], dict | None]
ALIAS = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}")


def validate_origin(url: str) -> None:
    parts = urlsplit(url)
    if (not parts.hostname or parts.username is not None or parts.password is not None
            or parts.path or parts.fragment or parts.query or parts.port == 0
            or parts.scheme not in ("https", "http")
            or (parts.scheme == "http" and parts.hostname not in ("127.0.0.1", "::1"))):
        raise ValueError("平台地址必须是受信 HTTPS 来源；仅回环地址允许 HTTP")


def private(path: Path) -> str:
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, os.geteuid())
                or info.st_mode & 0o077 or info.st_size > 65536):
            raise ValueError("需本人或 root 持有的私有配置文件")
        return stream.read(65537).decode().strip()


def load(path: Path) -> dict:
    cfg = json.loads(private(path))
    if not isinstance(cfg, dict) or set(cfg) - {"url", "token_file", "ca", "services", "archives", "businesses", "batches"}:
        raise ValueError("配置项无效")
    validate_origin(cfg["url"])
    if not Path(cfg["token_file"]).is_absolute() or ("ca" in cfg and not Path(cfg["ca"]).is_absolute()):
        raise ValueError("配置需要绝对路径")
    for key in ["services", "archives", "businesses", "batches"]:
        items = cfg.setdefault(key, {})
        if not isinstance(items, dict) or len(items) > 32 or not all(ALIAS.fullmatch(k) for k in items):
            raise ValueError("本机别名配置无效")
    for unit in cfg["services"].values():
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_@.-]{0,148}\.service", unit):
            raise ValueError("服务名无效")
    for entry in cfg["archives"].values():
        if (not isinstance(entry, dict) or set(entry) != {"path", "sha256"} or not Path(entry["path"]).is_absolute()
                or not re.fullmatch("[0-9a-f]{64}", entry["sha256"])):
            raise ValueError("归档配置无效")
    for name in cfg["businesses"].values():
        if not isinstance(name, str) or not name.startswith("/") or len(name.encode()) > 107:
            raise ValueError("业务接口需要本机绝对套接字路径")
    for record in cfg["batches"].values():
        if (not isinstance(record, dict) or set(record) != {"path", "max_age_seconds"}
                or not isinstance(record["path"], str) or not Path(record["path"]).is_absolute()
                or type(record["max_age_seconds"]) is not int or not 1 <= record["max_age_seconds"] <= 604800):
            raise ValueError("业务批次配置无效")
    return cfg


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


def connection(config: dict) -> Call:
    context = ssl.create_default_context(cafile=config.get("ca"))
    opener = build_opener(ProxyHandler({}), NoRedirect(), HTTPSHandler(context=context))
    token = private(Path(config["token_file"]))
    if not re.fullmatch(r"[0-9a-f-]{36}\.[a-zA-Z0-9_-]{43}", token):
        raise ValueError("节点凭据格式无效")

    def call(action: str, payload: dict) -> dict | None:
        request = Request(config["url"] + "/api/v1/execution/agent/" + action,
                          data=json.dumps(payload).encode(), method="POST",
                          headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
        with opener.open(request, timeout=10) as response:
            raw = response.read(16385)
            if response.status != 200 or len(raw) > 16384:
                raise ValueError("平台响应无效")
            return json.loads(raw)
    return call


def verify(entry: dict, stop: Event) -> dict:
    path = Path(entry["path"])
    if path.resolve(strict=True) != path:
        raise ValueError("文件包含链接")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise ValueError("不是普通文件")
        digest = hashlib.sha256()
        while chunk := stream.read(1024**2):
            if stop.is_set():
                raise TimeoutError
            digest.update(chunk)
        after = path.stat(follow_symlinks=False)
        if not os.path.samestat(before, after) or before.st_ctime_ns != after.st_ctime_ns:
            raise InterruptedError
        return {"verified": digest.hexdigest() == entry["sha256"], "bytes": before.st_size}


def business_health(name: str) -> dict:
    path = Path(name)
    if path.resolve(strict=True) != path or not stat.S_ISSOCK(path.lstat().st_mode):
        raise ValueError("需已登记的本地业务套接字")
    start = time.monotonic()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(5)
        sock.connect(name)
        sock.sendall(b"GET /health HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n")
        try:
            with http.client.HTTPResponse(sock) as response:
                response.begin()
                status = response.status
        except http.client.HTTPException as exc:
            raise ValueError("无效的业务健康响应") from exc
    return {"http_status": status, "latency_ms": int(1000 * (time.monotonic() - start))}


def business_batch(entry: dict) -> dict:
    path = Path(entry["path"])
    if path.resolve(strict=True) != path:
        raise ValueError("回执路径无效")
    record = json.loads(private(path))
    if (not isinstance(record, dict) or set(record) != {"finished_at", "status"}
            or record["status"] not in ("ok", "failed") or not isinstance(record["finished_at"], str)):
        raise ValueError("回执格式无效")
    stamp = datetime.fromisoformat(record["finished_at"])
    current = datetime.now(timezone.utc)
    if stamp.tzinfo is None or stamp > current:
        raise ValueError("回执时间无效")
    age = int((current - stamp).total_seconds())
    state = record["status"] if age <= entry["max_age_seconds"] else "stale"
    return {"batch_state": state, "age_seconds": age}


def perform(config: dict, kind: str, alias: str | None, stop: Event | None = None) -> dict:
    if kind == "business":
        return business_health(config["businesses"][alias])
    if kind == "batch":
        return business_batch(config["batches"][alias])
    if kind == "host" and alias is None:
        mem = {k: int(v.split()[0]) for k, v in (line.split(":", 1)
               for line in Path("/proc/meminfo").read_text().splitlines())}
        disk = shutil.disk_usage("/")
        return {"memory_percent": round(100 * (1 - mem["MemAvailable"] / mem["MemTotal"]), 2),
                "disk_percent": round(100 * disk.used / disk.total, 2), "load_1m": os.getloadavg()[0]}
    if kind == "service":
        response = subprocess.run(["/usr/bin/systemctl", "is-active", "--", config["services"][alias]],
                                  capture_output=True, text=True, timeout=10, env={"LC_ALL": "C"})
        state = response.stdout.strip()
        if state not in {"active", "inactive", "failed", "activating", "deactivating", "maintenance", "reloading"}:
            raise OSError("服务状态不可用")
        return {"state": state}
    if kind == "archive":
        return verify(config["archives"][alias], stop or Event())
    raise ValueError("任务类别无效")


def cycle(config: dict, call: Call) -> bool:
    job = call("poll", {k: sorted(config[k]) for k in ("archives", "services", "businesses", "batches") if k in config})
    if job is None:
        return False
    if not isinstance(job, dict) or set(job) != {"id", "lease", "kind", "alias"}:
        raise ValueError("派发结果无效")
    auth = {"id": job["id"], "lease": job["lease"]}
    stop = Event()
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=1) as executor:
        work = executor.submit(perform, config, job["kind"], job["alias"], stop)
        try:
            while not work.done():
                try:
                    work.result(timeout=15)
                except TimeoutError:
                    if work.done():
                        break
                    if time.monotonic() - started > 900:
                        stop.set()
                        break
                    call("renew", auth)
                except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
                    break
        finally:
            stop.set()
    try:
        report = {"result": work.result()}
    except KeyError:
        report = {"error": "not_configured"}
    except InterruptedError:
        report = {"error": "changed"}
    except (TimeoutError, subprocess.TimeoutExpired):
        report = {"error": "timeout"}
    except (OSError, ValueError):
        report = {"error": "unavailable"}
    call("complete", {**auth, **report})
    return True


def main() -> int:
    args = argparse.ArgumentParser(description="独立 Linux 执行节点")
    args.add_argument("--config", required=True, type=Path)
    args.add_argument("--once", action="store_true", help="领取最多一次后退出")
    args.add_argument("--check", action="store_true", help="仅核验本机配置")
    options = args.parse_args()
    config = load(options.config)
    call = connection(config)
    if options.check:
        print("配置检查通过")
        return 0
    while True:
        try:
            completed = cycle(config, call)
            if options.once:
                print("已上报" if completed else "当前无任务")
                return 0
            time.sleep(1 if completed else 10)
        except HTTPError as exc:
            exc.close()
            print(f"平台返回 HTTP {exc.code}", file=sys.stderr)
            if exc.code in {401, 403} or options.once:
                return 3
            time.sleep(10)
        except (OSError, ValueError):
            print("连接或响应异常，未确认的结果不自动重交", file=sys.stderr)
            if options.once:
                return 2
            time.sleep(10)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, KeyError, ValueError, TypeError):
        sys.exit("请检查节点配置、访问权限和 CA 文件")
