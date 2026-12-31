"""Offline management database maintenance with side-by-side recovery."""
from __future__ import annotations

import argparse
from collections.abc import Callable
import json
from pathlib import Path
import secrets

from management_backup import backup, read_manifest, restore
from management_runtime import (
    State, docker, provision_db, start_replicas, validate_db, verify_container, wait_api, wait_web,
)

Persist = Callable[[Path, State], None]
Gateway = Callable[[Path, str, State], None]


def stop(state: State, cid: str, role: str) -> None:
    verify_container(state, cid, role)
    docker("stop", "-t", "35", cid)


def replicas(state: State, slot: dict[str, str]) -> list[str]:
    members = [slot[key] for key in ("api", "peer") if key in slot]
    count = state.get("replicas", 1)
    if count not in (1, 2) or len(members) != count or len(set(members)) != count or "api" not in slot:
        raise ValueError("incomplete or duplicate API replica")
    for cid in members:
        verify_container(state, cid, "api")
    return members


def clear_sessions(state: State, cid: str) -> None:
    verify_container(state, cid, "database")
    docker("exec", cid, "psql", "-Xq", "-U", "postgres", "-d", "management", "-v", "ON_ERROR_STOP=1",
           "-c", "UPDATE auth_sessions SET revoked_at=now() WHERE revoked_at IS NULL")


def serve(home: Path, state: State, slot: str, gateway: Gateway) -> None:
    target = state["slots"][slot]
    validate_db(state, target["db"])
    members = replicas(state, target)
    verify_container(state, state["web"], "web")
    for cid in members:
        docker("start", cid)
    for cid in members:
        wait_api(state, cid)
    gateway(home, slot, state)
    docker("start", state["web"])
    wait_web(state)


def pause(state: State) -> None:
    active = state["slots"][state["active"]]
    members = replicas(state, active)
    verify_container(state, active["db"], "database")
    stop(state, state["web"], "web")
    for cid in members:
        stop(state, cid, "api")


def switch(home: Path, state: State, field: str, confirm: str, persist: Persist, gateway: Gateway) -> None:
    slot = state.get(field)
    old = state["active"]
    if slot is None or slot == old or confirm != slot:
        raise ValueError("confirm the exact destination slot with --confirm")
    target = state["slots"][slot]
    validate_db(state, target["db"])
    members = replicas(state, target)
    if set(members).intersection(replicas(state, state["slots"][old])):
        raise ValueError("replica shared across slots")
    state["phase"] = "switching"
    persist(home, state)
    try:
        pause(state)
        clear_sessions(state, target["db"])
        serve(home, state, slot, gateway)
    except BaseException:
        stop(state, state["web"], "web")
        for cid in members:
            stop(state, cid, "api")
        serve(home, state, old, gateway)
        state["phase"] = "ready"
        persist(home, state)
        raise
    state.update(active=slot, previous=old, phase="ready")
    if field == "pending":
        state.pop("pending")
    persist(home, state)


def create_backup(home: Path, state: State, directory: Path, persist: Persist, gateway: Gateway) -> None:
    if not directory.is_absolute() or directory.resolve() != directory or directory.exists():
        raise ValueError("specify a new absolute backup path")
    db = state["slots"][state["active"]]["db"]
    validate_db(state, db)
    state["phase"] = "backing_up"
    persist(home, state)
    try:
        pause(state)
        result = backup(db, state["id"], directory)
        state["last_backup"] = {k: result[k] for k in ("manifest_sha256", "revision", "tables", "rows")}
    finally:
        serve(home, state, state["active"], gateway)
        state["phase"] = "ready"
        persist(home, state)


def prepare_restore(home: Path, state: State, directory: Path, digest: str, persist: Persist) -> None:
    if state.get("pending"):
        raise ValueError("a verified recovery slot is already pending")
    if not directory.is_absolute() or directory.resolve() != directory or not directory.is_dir() or not digest:
        raise ValueError("a trusted directory and its external manifest digest are required")
    read_manifest(state["id"], directory, digest)
    slot = secrets.token_hex(6)
    secret = json.loads((home / "private.json").read_bytes())
    db = provision_db(state, slot, secret, None)
    target = {"db": db}
    try:
        result = restore(db, state["id"], directory, digest)
        validate_db(state, db)
        clear_sessions(state, db)
        start_replicas(home, state, slot, secret, target)
        for cid in replicas(state, target):
            stop(state, cid, "api")
    except BaseException:
        for key in ("api", "peer"):
            if key in target:
                stop(state, target[key], "api")
        stop(state, db, "database")
        state.setdefault("failed_candidates", []).append({"slot": slot, **target})
        persist(home, state)
        raise
    state["slots"][slot] = {**target, "source": result["manifest_sha256"]}
    state.update(pending=slot)
    persist(home, state)


def maintain(args: argparse.Namespace, state: State, persist: Persist, gateway: Gateway) -> None:
    home, action = args.home, args.action
    if action == "recover":
        if args.confirm != state["active"] or state["phase"] not in {"switching", "backing_up"}:
            raise ValueError("only recover an interrupted maintenance operation on its original slot")
        stop(state, state["web"], "web")
        for name, slot in state["slots"].items():
            if name != state["active"]:
                for cid in replicas(state, slot):
                    stop(state, cid, "api")
        serve(home, state, state["active"], gateway)
        state["phase"] = "ready"
        persist(home, state)
        return
    if state["phase"] != "ready":
        raise ValueError(f"interrupted operation: {state['phase']}, recorded slot {state['active']}")
    if action == "status":
        current = state["slots"][state["active"]]
        validate_db(state, current["db"])
        for cid in replicas(state, current):
            wait_api(state, cid)
        wait_web(state)
    elif action in {"backup", "restore"}:
        if not args.directory:
            raise ValueError("missing --directory")
        if action == "backup":
            create_backup(home, state, args.directory, persist, gateway)
        else:
            prepare_restore(home, state, args.directory, args.manifest_sha256, persist)
    elif action in {"activate", "rollback"}:
        field = "pending" if action == "activate" else "previous"
        switch(home, state, field, args.confirm, persist, gateway)
    else:
        raise ValueError("unknown maintenance operation")
