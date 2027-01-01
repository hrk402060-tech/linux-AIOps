"""Local operator controls for a source-installed site. Never delete a data volume."""
import argparse
from contextlib import nullcontext
from copy import deepcopy
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys

from platform_layout import require
import platform_requests as requests
import platform_rollout as rollout
import platform_setup as platform
import platform_site as site
import platform_snapshot as snapshot

OPS = ("versions", "upgrade", "rollback", "uninstall", "reinstall", "recovery", "backup", "restore",
       "switch", "revert", "retain", "apply", "cancel", "recover")


def options(argv: list[str]) -> argparse.Namespace:
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False, prog="sh install.sh")
    modes = cli.add_subparsers(dest="action", required=True)
    for key in OPS:
        mode = modes.add_parser(key, allow_abbrev=False)
        mode.add_argument("--home", type=Path, required=True)
        if key not in ("versions", "recovery"):
            mode.add_argument("--confirm", required=True, help="Exact installed project from versions")
        if key in ("upgrade", "rollback", "restore", "switch", "revert", "retain", "apply", "cancel"):
            mode.add_argument("--target", required=True)
    flags = [arg.split("=", 1)[0] for arg in argv if arg.startswith("--")]
    if len(flags) != len(set(flags)):
        cli.error("duplicate option")
    return cli.parse_args(argv)


def archive_root(home: Path, state: dict) -> Path:
    root = home.parent / (state["project"] + "-snapshots")
    root.mkdir(mode=0o700, exist_ok=True)
    site.private(root)
    return root


def database(home: Path, state: dict, cfg: dict, action: str, target: str | None, cid: str) -> dict:
    require(state["mode"] == "single", "database maintenance belongs to the external DBA")
    if action == "retain":
        slot = "candidate" if state.get("candidate") else "previous"
        require(target and state.get(slot, {}).get("id") == target, "unknown volume reference")
        snapshot.validate_candidate(state, state[slot]["volume"])
        rollout.checkpoint(home, state, cfg, action)
        state.setdefault("retained", []).append(state.pop(slot)["volume"])
        return {"retained": target}
    requests.validate({"action": action, "target": target, "revision": state["version"],
                       "actor": "local", "requested_at": requests.now()}, state)
    if action in ("switch", "revert"):
        rollout.switch_db(home, state, cfg, "candidate" if action == "switch" else "previous")
        return {"previous": state.get("previous", {}).get("id")}
    root = archive_root(home, state)
    rollout.checkpoint(home, state, cfg, action)
    if action == "backup":
        require(len(state.get("points", [])) < 512, "backup index full")
        key = secrets.token_hex(16)
        rollout.stop(home, state)
        info = snapshot.backup(home, state, cid, root / key)
        stamp = site.read(root / key / "manifest.json")["created_at"]
        state.setdefault("points", []).insert(0, {**info, "id": key, "created_at": stamp,
                                                    "volume": site.active_volume(state)})
        rollout.up(home, state)
        site.running(home, state, cfg)
        return {"point": key, "manifest_sha256": info["manifest_sha256"]}
    if action == "restore":
        point = next(p for p in state["points"] if p["id"] == target)
        require(re.fullmatch(requests.IDENT, point["id"]), "invalid point")
        info = snapshot.restore(home, state, cid, root / point["id"], point["manifest_sha256"])
        state["candidate"] = {"id": secrets.token_hex(16), "point": target, **info}
        return {"candidate": state["candidate"]["id"], "tables": info["tables"], "rows": info["rows"]}
    raise ValueError("unexpected database action")


def inspect(home: Path, state: dict, action: str) -> dict:
    base = {"project": state["project"], "phase": state["phase"], "mode": state["mode"]}
    if action == "versions":
        installed = state.get("release", "legacy")
        offered = rollout.version(platform.ROOT)
        return {**base, "installed": installed, "available": offered, "different": installed != offered,
                "rollback": state.get("rollback", {}).get("id")}
    require(state["mode"] == "single" and state.get("version"), "upgrade to enable the local recovery interface")
    pending = requests.read(home)
    if pending:
        try:
            requests.validate(pending, state)
        except ValueError:
            pending = {"invalid": True, "revision": state["version"]}
    return {**base, **requests.view(state), "requested": pending,
            "retained_count": len(state.get("retained", []))}


def dispatch(home: Path, state: dict, cfg: dict, args: argparse.Namespace) -> dict:
    if args.action in ("versions", "recovery"):
        return inspect(home, state, args.action)
    require(args.confirm == state["project"], "wrong installation confirmation")
    action, target = args.action, getattr(args, "target", None)
    pending = requests.read(home)
    state.setdefault("version", secrets.token_hex(16))
    if action == "cancel":
        require(pending and state["version"] == target, "no matching pending request")
        rollout.checkpoint(home, state, cfg, action)
        requests.consume(home)
        return {"cancelled": True}
    require((action == "apply") == (pending is not None), "review the pending maintenance request")
    if action == "reinstall":
        rollout.reinstall(home, state, cfg)
        return {"reinstalled": True}
    require(state["phase"] == "ready", "installation not ready")
    ids = site.running(home, state, cfg)
    if pending:
        require(target == state["version"], "wrong maintenance revision")
        requests.validate(pending, state)
        requests.verify_audit(ids["backend"], pending)
        action, target = pending["action"], pending["target"]
    if action in ("upgrade", "rollback"):
        return rollout.application(home, state, cfg, action, target)
    site.idle(state, cfg)
    if action == "uninstall":
        rollout.detach(home, state, cfg)
        return {"volumes_preserved": True}
    return database(home, state, cfg, action, target, ids.get("postgres", ""))


def transaction(home: Path, state: dict, cfg: dict, args: argparse.Namespace) -> dict:
    if args.action in ("versions", "recovery"):
        return inspect(home, state, args.action)
    before = deepcopy(state)
    requests.record(home, before, "attempt", action=args.action, target=getattr(args, "target", None))
    try:
        result = dispatch(home, state, cfg, args)
        if args.action == "apply":
            requests.consume(home)
        rollout.completed(home, state)
    except (Exception, KeyboardInterrupt):
        if (home / rollout.JOURNAL).exists():
            rollout.recover(home, before["project"])
        raise
    requests.record(home, state, "completed", action=args.action, result=result)
    return {"project": state["project"], "phase": state["phase"], **result}


def maintain(args: argparse.Namespace) -> dict:
    home = args.home
    platform.check_local()
    site.private(home)
    with site.locked(home):
        inbox = home / "maintenance/inbox"
        require(not inbox.exists() or (inbox.resolve() == inbox and inbox.is_dir()), "invalid inbox")
        with site.locked(inbox) if inbox.exists() else nullcontext():
            if args.action == "recover":
                return rollout.recover(home, args.confirm)
            require(not os.path.lexists(home / rollout.JOURNAL), "maintenance was interrupted; use recover")
            state, cfg = site.load(home)
            return transaction(home, state, cfg, args)


def main(argv: list[str]) -> int:
    args = options(argv)
    try:
        print(json.dumps(maintain(args), sort_keys=True))
        return 0
    except (ValueError, RuntimeError, OSError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        reason = str(exc) if type(exc) in (ValueError, RuntimeError) else type(exc).__name__
        print(f"维护未完成：{reason}。请核对状态与维护记录。", file=sys.stderr)
        return 1
