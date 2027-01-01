"""Narrow, versioned exchange between the management page and local maintenance."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import secrets
import stat

from platform_layout import require, unique
import platform_setup as platform
import platform_site as site

IDENT = "[0-9a-f]{32}"


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def view(state: dict) -> dict:
    phase = state["phase"]
    candidate = state.get("candidate", {}).get("id")
    previous = state.get("previous", {}).get("id")
    if phase == "ready":
        phase = "prepared" if candidate else "switched" if previous else "ready"
    return {"phase": phase, "revision": state["version"], "candidate": candidate, "previous": previous,
            "points": [{k: row[k] for k in ("id", "created_at", "tables", "rows")}
                       for row in state.get("points", [])
                       if row.get("volume", site.active_volume(state)) == site.active_volume(state)]}


def mount(home: Path, state: dict, config: dict) -> None:
    if state["mode"] != "single":
        return
    image = config["services"]["backend"]["image"]
    uid = platform.docker("run", "--rm", "--network", "none", "--pull", "never", "--read-only",
                          "--entrypoint", "id", image, "-u")
    require(uid.isdigit() and 0 < int(uid) < 2**31, "non-root application required")
    root = home / "maintenance"
    root.mkdir(mode=0o700, exist_ok=True)
    site.private(root)
    for name in ("view", "inbox"):
        path = root / name
        path.mkdir(mode=0o755 if name == "view" else 0o700, exist_ok=True)
        require(path.is_dir() and path.resolve() == path, "invalid maintenance directory")
    (root / "view").chmod(0o755)
    os.chown(root / "inbox", int(uid), -1)
    config["services"]["backend"]["volumes"] = [site.STORAGE, site.VIEW, site.INBOX]
    state.setdefault("version", secrets.token_hex(16))
    project(home, state)


def project(home: Path, state: dict) -> None:
    directory = home / "maintenance/view"
    if state["mode"] == "single" and directory.is_dir():
        require(directory.resolve() == directory and directory.stat().st_uid == 0, "invalid view")
        site.replace(directory / "status.json", view(state), public=True)


def read(home: Path) -> dict | None:
    path = home / "maintenance/inbox/request.json"
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        meta = os.fstat(fd)
        require(stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1 and 0 < meta.st_size <= 4096,
                "unsafe or incomplete request")
        raw = stream.read(4097)
        require(len(raw) == meta.st_size, "request changed while reading")
    payload = json.loads(raw, object_pairs_hook=unique)
    require(isinstance(payload, dict), "invalid request")
    return payload


def validate(payload: dict, state: dict) -> None:
    require(set(payload) == {"action", "target", "revision", "actor", "requested_at"}
            and re.fullmatch(r"[A-Za-z0-9._-]{1,64}", payload["actor"])
            and payload["revision"] == state["version"], "invalid or stale request")
    when = datetime.fromisoformat(payload["requested_at"])
    require(when.utcoffset() == timedelta(0) and timedelta(0) <= datetime.now(timezone.utc) - when
            < timedelta(minutes=30), "request expired")
    summary = view(state)
    action, target = payload["action"], payload["target"]
    phase = summary["phase"]
    if action == "backup":
        require(target is None and phase in ("ready", "switched"), "backup unavailable")
        return
    require(isinstance(target, str) and re.fullmatch(IDENT, target), "invalid target")
    if action == "restore":
        require(phase == "ready" and any(row["id"] == target for row in summary["points"]), "invalid point")
    else:
        require((action == "switch" and phase == "prepared" and target == summary["candidate"])
                or (action == "revert" and phase == "switched" and target == summary["previous"]),
                "invalid transition")


def verify_audit(cid: str, payload: dict) -> None:
    # Match the durable intent and recheck the requesting administrator's current authority.
    program = """import json, psycopg, sys
p = json.loads(sys.argv[1])
with psycopg.connect(options='-c statement_timeout=5000') as c:
    c.read_only=True
    rows = c.execute('''SELECT a.after_snapshot FROM cmdb_change_audits a JOIN users u ON u.id=a.operator_user_id
      WHERE a.entity_type='platform_maintenance' AND a.action='request' AND a.entity_id=%s
      AND u.enabled AND u.role='admin' AND u.username=%s AND a.operator_username=u.username''',
      (p['revision'],p['actor'])).fetchall()
    expected = {k:v for k,v in p.items() if k!='actor'}
    print(int(sum(row[0] == expected for row in rows) == 1))"""
    found = platform.docker("exec", cid, "python", "-B", "-c", program, json.dumps(payload))
    require(found == "1", "request does not match an active administrator and audit record")


def consume(home: Path) -> None:
    path = home / "maintenance/inbox"
    (path / "request.json").unlink()
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def record(home: Path, state: dict, event: str, **fields: object) -> None:
    entry = {"time": now(), "event": event, "project": state["project"], **fields}
    fd = os.open(home / "maintenance.jsonl", os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a", encoding="utf8") as stream:
        stream.write(json.dumps(entry, sort_keys=True) + "\n")
        stream.flush()
        os.fsync(fd)
