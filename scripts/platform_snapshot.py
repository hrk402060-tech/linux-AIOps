"""PostgreSQL 16 native snapshots for new single-host platform installations."""
from datetime import datetime, timezone
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import BinaryIO

import management_backup as native
from platform_layout import require, unique
from platform_snapshot_runtime import PG, PSQL, active, candidate, docker, sql, verify_source
from platform_snapshot_runtime import validate_candidate as validate_candidate

FORMAT = "platform-pg16-v1"
# PG16 can move this varchar[] cast onto the two literals after pg_restore.
# Pin both complete definitions so a different predicate never compares equal.
_ACTIVE = "uq_kubernetes_collection_active"
_PREFIX = (f"CREATE UNIQUE INDEX {_ACTIVE} ON public.kubernetes_collection_runs USING btree (cluster_id) "
           "WHERE ((state)::text = ANY (")
_MIGRATED = _PREFIX + "(ARRAY['queued'::character varying, 'running'::character varying])::text[]))"
_RESTORED = _PREFIX + "ARRAY[('queued'::character varying)::text, ('running'::character varying)::text]))"
CHECK = """
SELECT system_identifier, current_setting('server_version_num')::int / 10000,
       (SELECT count(*) FROM pg_stat_activity WHERE datname=current_database()
        AND pid<>pg_backend_pid() AND backend_type='client backend'),
       (SELECT count(*) FROM pg_prepared_xacts WHERE database=current_database()),
       (SELECT count(*) FROM pg_class WHERE relnamespace='public'::regnamespace)
       + (SELECT count(*) FROM pg_type WHERE typnamespace='public'::regnamespace)
       + (SELECT count(*) FROM pg_proc WHERE pronamespace='public'::regnamespace)
FROM pg_control_system(), pg_roles r JOIN pg_database d ON d.datdba=r.oid
WHERE d.datname='platform' AND r.rolname='platform' AND r.rolcanlogin AND NOT pg_is_in_recovery()
AND NOT EXISTS (SELECT FROM pg_namespace WHERE nspname NOT IN ('public','information_schema')
                AND nspname !~ '^pg_');
"""
POLICY = """
SELECT (SELECT version_num FROM public.alembic_version)='20261231_61'
   AND EXISTS (SELECT FROM public.users WHERE enabled AND role='admin')
   AND NOT EXISTS (SELECT FROM public.platform_data_jobs WHERE active_key IS NOT NULL
                   OR status IN ('queued','running'));
"""
REVOKE = """
WITH changed AS (UPDATE public.auth_sessions SET revoked_at=now() WHERE revoked_at IS NULL RETURNING 1)
SELECT count(*) FROM changed;
"""
CONTENT = r"""
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL TIME ZONE 'UTC';
SELECT format('SELECT %L, encode(sha256(convert_to(row_to_json(t)::text,''UTF8'')),''hex'') COLLATE "C"
               FROM public.%I t ORDER BY 2', tablename, tablename)
FROM pg_tables WHERE schemaname='public' ORDER BY tablename COLLATE "C"
\gexec
ROLLBACK;
"""


def identity(cid: str, *, idle: bool, empty: bool = False) -> str:
    values = sql(cid, CHECK).split("|")
    require(len(values) == 5 and values[0].isdigit() and values[1] == "16", "invalid PG16 site")
    require(not idle or values[2:4] == ["0", "0"], "database still in use")
    if empty:
        require(values[4] == "0", "nonempty candidate")
    else:
        require(sql(cid, POLICY) == "t", "resolve active jobs and verify the enabled administrator")
    return values[0]


def clear_sessions(cid: str) -> int:
    count = int(sql(cid, REVOKE))
    require(sql(cid, "SELECT count(*) FROM public.auth_sessions WHERE revoked_at IS NULL;") == "0",
            "failed to revoke old sessions")
    return count


def revoke_sessions(cid: str) -> int:
    active(cid)
    identity(cid, idle=True)
    return clear_sessions(cid)


def inventory(cid: str) -> dict:
    instructions = native.INVENTORY.replace("'manager'::regrole", "'platform'::regrole")
    report = inventory_report(sql(cid, instructions))
    with tempfile.TemporaryFile() as output:
        docker("exec", "-i", cid, *PSQL, query=CONTENT, dest=output, timeout=1800)
        output.seek(0)
        report["content_sha256"] = file_digest(output, "sha256").hexdigest()
    return report


def inventory_report(raw: str) -> dict:
    entries = [json.loads(line) for line in raw.splitlines()]
    require(entries and entries[-1] == ["invalid", 0], "invalid database objects or ownership")
    for entry in entries:
        if entry == ["index", _ACTIVE, _RESTORED]:
            entry[2] = _MIGRATED
    counts = {row[1]: row[2] for row in entries if row[0] == "table"}
    report = {"counts": counts, "tables": len(counts), "rows": sum(counts.values()),
              "revision": next((row[1] for row in entries if row[0] == "revision"), "")}
    for kind in ("seq", "index"):
        values = [row for row in entries if row[0] == kind]
        report[kind + "_count"] = len(values)
        report[kind + "_sha256"] = sha256(json.dumps(values).encode()).hexdigest()
    native.validate(report)
    return report


def ready_path(home: Path, path: Path) -> None:
    require(path.is_absolute() and path.resolve() == path and path.parent.is_dir()
            and not path.is_relative_to(home) and not home.is_relative_to(path), "separate archive directory required")


def summary(pin: str, report: dict) -> dict:
    return {"manifest_sha256": pin, "tables": report["tables"], "rows": report["rows"],
            "revision": report["revision"], "content_sha256": report["content_sha256"]}


def backup(home: Path, state: dict, cid: str, directory: Path) -> dict:
    ready_path(home, directory)
    require(not os.path.lexists(directory), "backup directory exists")
    verify_source(home, state, cid)
    original = identity(cid, idle=True)
    before = inventory(cid)
    with tempfile.TemporaryDirectory(dir=directory.parent) as temp:
        staging = Path(temp)
        with (staging / "platform.dump").open("x+b") as dump:
            if os.name == "posix":
                os.fchmod(dump.fileno(), 0o600)
            docker("exec", cid, "pg_dump", *PG, "-Fc", "--no-acl", dest=dump, timeout=1800)
            dump.seek(0)
            require(dump.read(5) == b"PGDMP", "invalid PostgreSQL dump")
            dump.seek(0)
            archive = file_digest(dump, "sha256").hexdigest()
            os.fsync(dump.fileno())
        verify_source(home, state, cid)
        require(identity(cid, idle=True) == original and inventory(cid) == before, "source changed during backup")
        data = {"format": FORMAT, "project": state["project"], "system_id": original,
                "archive_sha256": archive, "created_at": datetime.now(timezone.utc).isoformat(),
                "inventory": before}
        raw = json.dumps(data, sort_keys=True).encode()
        with (staging / "manifest.json").open("xb") as manifest:
            if os.name == "posix":
                os.fchmod(manifest.fileno(), 0o600)
            manifest.write(raw)
            manifest.flush()
            os.fsync(manifest.fileno())
        native.publish(staging, directory)
    return {"status": "backed_up", "system_id": original, **summary(sha256(raw).hexdigest(), before)}


def read_archive(directory: Path, expected: str, state: dict, staging: BinaryIO, *, archive_format: str = FORMAT) -> dict:
    require(re.fullmatch("[0-9a-f]{64}", expected), "invalid manifest digest")
    manifest = directory / "manifest.json"
    dump = directory / "platform.dump"
    require(directory.is_dir() and not directory.is_symlink()
            and all(f.is_file() and not f.is_symlink() and f.stat().st_nlink == 1 for f in (manifest, dump)),
            "expected native snapshot files")
    if os.name == "posix":
        require(all(f.stat().st_uid == os.geteuid() and not f.stat().st_mode & 0o077
                    for f in (directory, manifest, dump)), "private archive permissions required")
    require(manifest.stat().st_size <= 1024**2, "manifest too large")
    raw = manifest.read_bytes()
    require(sha256(raw).hexdigest() == expected, "manifest digest mismatch")
    data = json.loads(raw, object_pairs_hook=unique)
    require(isinstance(data, dict) and data.get("format") == archive_format and data.get("project") == state["project"],
            "incorrect archive installation")
    native.validate(data.get("inventory"))
    with dump.open("rb") as source:
        shutil.copyfileobj(source, staging, 1024**2)
    staging.seek(0)
    require(staging.read(5) == b"PGDMP", "invalid archive type")
    staging.seek(0)
    require(file_digest(staging, "sha256").hexdigest() == data.get("archive_sha256"), "archive digest mismatch")
    staging.seek(0)
    return data


def restore(home: Path, state: dict, cid: str, directory: Path, expected: str) -> dict:
    ready_path(home, directory)
    with tempfile.TemporaryFile() as stream:
        data = read_archive(directory, expected, state, stream)
        image = verify_source(home, state, cid)
        original = identity(cid, idle=False)
        require(data.get("system_id") == original, "incorrect source database identity")
        with candidate(home, state, image) as (target, volume):
            system = identity(target, idle=True, empty=True)
            require(system != original, "candidate and source are not independent")
            docker("exec", "-i", target, "pg_restore", *PG, "--exit-on-error", "--single-transaction",
                   "--no-owner", "--no-acl", src=stream, timeout=1800)
            require(identity(target, idle=True) == system, "candidate identity changed")
            report = inventory(target)
            require(report == data["inventory"], "restored inventory differs")
            revoked = clear_sessions(target)
            verify_source(home, state, cid)
            require(identity(cid, idle=False) == original, "source database changed")
    return {"status": "verified", "volume": volume, "system_id": system, "revoked_sessions": revoked,
            **summary(expected, report)}
