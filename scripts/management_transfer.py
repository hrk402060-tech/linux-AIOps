"""Cold transfer of one independent management station into a new installation."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
from uuid import uuid4

import management_backup as pg
import management_install as station
import management_recovery as recovery
from management_exchange import read_key, verify, write_receipt
from management_media import export_media, import_media
from management_runtime import State, docker, provision_db, start_replicas, start_web, validate_db, wait_api, wait_web


def _idle(state: State, db: str) -> None:
    validate_db(state, db)
    query = ("SELECT NOT EXISTS (SELECT FROM platform_data_jobs WHERE active_key IS NOT NULL "
             "OR status IN ('queued','running')) AND EXISTS (SELECT FROM users WHERE enabled AND role='admin')")
    if pg.docker(*pg.inspect(db, state["id"]), *pg.PSQL, sql=query + ";") != "t":
        raise ValueError("finish data jobs and verify an enabled administrator first")


def export_station(home: Path, state: State, directory: Path, confirm: str) -> State:
    if state["phase"] != "ready" or state.get("pending") or confirm != state["id"]:
        raise ValueError("confirm the ready source installation and resolve pending restores first")
    if (not directory.is_absolute() or directory.resolve() != directory or directory.exists()
            or not directory.parent.is_dir() or directory.is_relative_to(home)):
        raise ValueError("a new transfer directory outside the installation is required")
    db = state["slots"][state["active"]]["db"]
    _idle(state, db)
    key = json.loads((home / "private.json").read_bytes())["master"]
    state["phase"] = "backing_up"
    station.persist(home, state)
    try:
        recovery.pause(state)
        _idle(state, db)
        with tempfile.TemporaryDirectory(dir=directory.parent) as temp:
            staging = Path(temp)
            (staging / "media").mkdir(mode=0o700)
            info = pg.backup(db, state["id"], staging / "database")
            records = export_media(state, db, staging / "media")
            pin = write_receipt(staging, state["id"], str(info["manifest_sha256"]), records, key)
            verify(staging, pin, state["id"], key)
            pg.publish(staging, directory)
        state.update(phase="parked", transfer_sha256=pin)
        station.persist(home, state)
        return state
    except BaseException:
        recovery.serve(home, state, state["active"], station.gateway)
        state["phase"] = "ready"
        state.pop("transfer_sha256", None)
        station.persist(home, state)
        raise


def _register(state: State, db: str, metadata: State, records: list[dict]) -> None:
    _idle(state, db)
    values = {"source_suffix": str(metadata["install_id"])[-8:], "backed_up_at": metadata["created_at"],
              "restored_at": datetime.now(timezone.utc).isoformat(), "tables": metadata["inventory"]["tables"],
              "rows": metadata["inventory"]["rows"], "artifacts": len(records)}
    sql = """
    BEGIN;
    SET LOCAL ROLE manager;
    SET LOCAL search_path = pg_catalog;
    UPDATE public.auth_sessions SET revoked_at=now() WHERE revoked_at IS NULL;
    INSERT INTO public.platform_settings (key,value,updated_at,updated_by)
    VALUES ('management.relocation', :'receipt', now(), 'management-transfer')
    ON CONFLICT (key) DO UPDATE SET value=excluded.value,updated_at=now(),updated_by=excluded.updated_by;
    INSERT INTO public.cmdb_change_audits
        (id,entity_type,entity_id,action,after_snapshot,operator_username,trace_id,occurred_at)
    VALUES (:'id','platform_data','management.relocation','relocated',:'receipt'::json,
            'management-transfer',:'id',now());
    COMMIT;
    """
    pg.docker(*pg.inspect(db, state["id"]), *pg.PSQL, "-v", "receipt=" + json.dumps(values),
              "-v", "id=" + str(uuid4()), sql=sql)
    state["relocation"] = values


def receive(home: Path, directory: Path, source: str, expected: str, key: str,
            bind: str, port: int, replicas: int) -> State:
    if (not home.is_absolute() or home.resolve() != home or os.path.lexists(home)
            or home.is_relative_to(directory) or replicas not in (1, 2)):
        raise ValueError("an unused, absolute destination outside the transfer is required")
    address = station.origin(bind, port)
    item, metadata = verify(directory, expected, source, key)
    with socket.socket() as probe:
        probe.bind((bind, port))
    station.verify_files(station.BUNDLE)
    state: State = {"id": secrets.token_hex(16), "origin": address, "bind": bind, "port": port,
                    "images": station.images(), "active": "a", "slots": {}, "phase": "receiving",
                    "source": source, "transfer_sha256": expected, "replicas": replicas}
    station.new_home(home)
    station.persist(home, state)
    try:
        station.install_files(home)
        secret = {"db": secrets.token_hex(32), "master": key}
        station.write(home / "private.json", json.dumps(secret))
        station.prepare_network(state)
        db = provision_db(state, "a", secret, None)
        state["slots"]["a"] = target = {"db": db}
        pg.restore(db, state["id"], directory / "database", item["database"], approved_origin=source)
        import_media(state, db, directory / "media", item["media"])
        _register(state, db, metadata, item["media"])
        start_replicas(home, state, "a", secret, target)
        for cid in recovery.replicas(state, target):
            recovery.stop(state, cid, "api")
        state["phase"] = "staged"
        station.persist(home, state)
        return state
    except BaseException:
        state["phase"] = "failed"
        station.persist(home, state)
        station.cleanup_owned(state, allow_data=True)
        raise


def activate(home: Path, state: State, offline: str) -> None:
    if state["phase"] not in ("staged", "activating") or offline != state.get("source") or not offline:
        raise ValueError("confirm the offline source ID for this staged destination")
    target = state["slots"]["a"]
    validate_db(state, target["db"])
    peers = recovery.replicas(state, target)
    state["phase"] = "activating"
    station.persist(home, state)
    try:
        for cid in peers:
            docker("start", cid)
            wait_api(state, cid)
        station.gateway(home, "a", state)
        if state.get("web"):
            recovery.verify_container(state, state["web"], "web")
            docker("start", state["web"])
        else:
            state["web"] = start_web(home, state)
            station.persist(home, state)
        wait_web(state)
        state["phase"] = "ready"
        station.persist(home, state)
    except BaseException:
        if state.get("web"):
            recovery.stop(state, state["web"], "web")
        for cid in peers:
            recovery.stop(state, cid, "api")
        state["phase"] = "staged"
        station.persist(home, state)
        raise


def resume(home: Path, state: State, offline: str) -> None:
    if state.get("phase") != "parked" or not offline or state.get("transfer_sha256") != offline:
        raise ValueError("confirm the abandoned transfer digest after taking the destination offline")
    recovery.serve(home, state, state["active"], station.gateway)
    state["phase"] = "ready"
    state.pop("transfer_sha256")
    station.persist(home, state)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("export", "verify", "receive", "activate", "resume", "status"):
        command = commands.add_parser(name, allow_abbrev=False)
        if name != "verify":
            command.add_argument("--home", type=Path, required=True)
        if name in {"verify", "export", "receive"}:
            command.add_argument("--directory", type=Path, required=True)
            command.add_argument("--source-id", required=True)
        if name in {"verify", "receive"}:
            command.add_argument("--key-file", type=Path, required=True)
            command.add_argument("--transfer-sha256", required=True)
        if name == "receive":
            command.add_argument("--bind", default="127.0.0.1")
            command.add_argument("--port", type=int, default=18088)
            command.add_argument("--api-replicas", type=int, choices=(1, 2), default=2)
        if name == "activate":
            command.add_argument("--source-offline", required=True)
        if name == "resume":
            command.add_argument("--destination-offline", required=True)
    return parser


def _existing(args: argparse.Namespace) -> State:
    import fcntl
    descriptor = os.open(args.home, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = station.read(args.home)
        if args.action == "export":
            export_station(args.home, state, args.directory, args.source_id)
        elif args.action == "activate":
            activate(args.home, state, args.source_offline)
        elif args.action == "resume":
            resume(args.home, state, args.destination_offline)
        return state
    finally:
        os.close(descriptor)


def main() -> None:
    args = _parser().parse_args()
    os.umask(0o077)
    if sys.platform != "linux" or os.geteuid() != 0:
        raise ValueError("run as the local Linux administrator")
    if args.action != "verify":
        host = docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
        if not host.startswith("unix:///") or not os.environ.get("DOCKER_HOST", host).startswith("unix:///"):
            raise ValueError("a local Docker socket is required")
    if args.action in ("receive", "verify"):
        key = read_key(args.key_file, args.directory)
        if args.action == "verify":
            item, db = verify(args.directory, args.transfer_sha256, args.source_id, key)
            print(json.dumps({"verified": True, "artifacts": len(item["media"]), "tables": db["inventory"]["tables"]}))
            return
        state = receive(args.home, args.directory, args.source_id, args.transfer_sha256,
                        key, args.bind, args.port, args.api_replicas)
    else:
        state = _existing(args)
    print(json.dumps({name: state[name] for name in
                      ("id", "phase", "origin", "replicas", "transfer_sha256", "relocation") if name in state}))


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as error:
        sys.exit(str(error) if type(error) in {ValueError, RuntimeError} else type(error).__name__)
