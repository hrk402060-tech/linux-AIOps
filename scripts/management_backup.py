"""Back up a stopped-write management database or verify a separate empty candidate."""
import argparse
from contextlib import contextmanager
import ctypes
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from threading import Timer
from typing import BinaryIO, Iterator

PG = ("-h", "/var/run/postgresql", "-p", "5432", "-w", "-U", "postgres", "-d", "management")
PSQL = ("psql", *PG, "-XAtq", "-v", "ON_ERROR_STOP=1")
INSPECT = ('{{.Id}} {{.State.Running}} {{index .Config.Labels "io.workposition.install"}} '
           '{{index .Config.Labels "io.workposition.role"}} {{.HostConfig.NetworkMode}} '
           '{{len .HostConfig.PortBindings}} '
           '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql/data"}}{{.Type}}{{end}}{{end}} '
           '{{range .NetworkSettings.Networks}}{{.NetworkID}} {{end}}')
CHECK_SQL = """
SELECT system_identifier, current_setting('server_version_num')::int / 10000,
       (SELECT count(*) FROM pg_stat_activity WHERE datname=current_database()
        AND pid<>pg_backend_pid() AND backend_type='client backend'),
       (SELECT count(*) FROM pg_prepared_xacts WHERE database=current_database()),
       (SELECT count(*) FROM pg_class WHERE relnamespace='public'::regnamespace)
       + (SELECT count(*) FROM pg_type WHERE typnamespace='public'::regnamespace)
       + (SELECT count(*) FROM pg_proc WHERE pronamespace='public'::regnamespace)
FROM pg_control_system(), pg_roles r JOIN pg_database d ON d.datdba=r.oid
WHERE d.datname='management' AND r.rolname='manager' AND r.rolcanlogin
AND NOT (r.rolsuper OR r.rolcreatedb OR r.rolcreaterole OR r.rolreplication OR r.rolbypassrls)
AND NOT EXISTS (SELECT FROM pg_namespace WHERE nspname NOT IN ('public','information_schema')
                AND nspname !~ '^pg_');
"""
INVENTORY = r"""
SELECT 'SELECT json_build_array(''revision'',version_num) FROM public.alembic_version;'
WHERE to_regclass('public.alembic_version') IS NOT NULL
\gexec
SELECT format('SELECT json_build_array(''table'',%L,count(*)) FROM public.%I;',tablename,tablename)
FROM pg_tables WHERE schemaname='public' ORDER BY tablename COLLATE "C"
\gexec
SELECT format('SELECT json_build_array(''seq'',%L,last_value,is_called,%s,%s,%s,%s,%s,%L)
    FROM public.%I;',sequencename,start_value,min_value,max_value,increment_by,cache_size,cycle,sequencename)
FROM pg_sequences WHERE schemaname='public' ORDER BY sequencename COLLATE "C"
\gexec
SELECT json_build_array('index',indexname,indexdef)
FROM pg_indexes WHERE schemaname='public' ORDER BY indexname COLLATE "C";
SELECT json_build_array('invalid',
    (SELECT count(*) FROM pg_index WHERE NOT indisvalid OR NOT indisready)
    + (SELECT count(*) FROM pg_constraint WHERE NOT convalidated)
    + (SELECT count(*) FROM pg_class WHERE relnamespace='public'::regnamespace
        AND relowner<>'manager'::regrole));
"""


def require(ok: bool, reason: str) -> None:
    if not ok:
        raise ValueError(reason)


def docker(*args: str, sql: str | None = None, source: BinaryIO | None = None,
           output: BinaryIO | None = None) -> str:
    result = subprocess.run(["docker", *args], stdin=source, input=sql.encode() if sql else None,
                            stdout=output or subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=1800)
    require(result.returncode == 0, f"{args[0]} operation failed")
    return (result.stdout or b"").decode().strip()


def inspect(container: str, site: str) -> tuple[str, ...]:
    host = os.environ.get("DOCKER_HOST") if not os.environ.get("DOCKER_CONTEXT") else ""
    host = host or docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    require(host.startswith(("unix:///", "npipe:////./pipe/")), "local Docker engine required")
    fields = docker("container", "inspect", "--format", INSPECT, container).split()
    require(len(fields) == 8 and fields[1:4] == ["true", site, "database"], "invalid container or labels")
    cid, mode, network = fields[0], fields[4], fields[7]
    require(bool(re.fullmatch("[a-f0-9]{64}", cid)) and fields[5:7] == ["0", "volume"],
            "private database volume required")
    require(mode == "none" or docker("network", "inspect", "--format", "{{.Internal}}", network) == "true",
            "isolated database network required")
    return "exec", "-i", "--user", "postgres", cid


def check(db: tuple[str, ...], original: str | None = None) -> str:
    fields = docker(*db, *PSQL, sql=CHECK_SQL).split("|")
    require(len(fields) == 5 and fields[1] == "16", "expected PostgreSQL 16 with manager as owner")
    require(fields[2:4] == ["0", "0"], "management database not idle")
    if original is not None:
        require(original != fields[0], "refusing the source database")
        require(fields[4] == "0", "candidate must be empty")
    return fields[0]


@contextmanager
def snapshot(db: tuple[str, ...]) -> Iterator[str]:
    # The last -f holds the exporting transaction open until both clients finish.
    args = ["docker", *db, *PSQL, "-c", "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY",
            "-c", "SELECT pg_export_snapshot()", "-f", "-"]
    with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as proc:
        timer = Timer(30, proc.kill)
        timer.start()
        try:
            assert proc.stdout is not None
            token = proc.stdout.readline().decode().strip()
            require(bool(re.fullmatch("[a-fA-F0-9-]+", token)), "exporting snapshot failed")
            timer.cancel()
            yield token
        finally:
            timer.cancel()
            try:
                proc.communicate(b"ROLLBACK;\n", timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                raise
        require(proc.returncode == 0, "snapshot connection lost")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def validate(report: object) -> None:
    if not isinstance(report, dict) or report.get("revision") != "20261231_61":
        raise ValueError("unexpected inventory revision")
    counts = report.get("counts")
    require(isinstance(counts, dict) and len(counts) == report.get("tables") == 84
            and counts.get("alembic_version") == 1
            and all(type(n) is int and n >= 0 for n in counts.values())
            and sum(counts.values()) == report.get("rows"), "unexpected inventory")
    for kind in ("seq", "index"):
        size = report.get(kind + "_count")
        require(type(size) is int and size >= 0
                and bool(re.fullmatch("[a-f0-9]{64}", str(report.get(kind + "_sha256")))),
                "invalid inventory digest")


def inventory(db: tuple[str, ...], token: str = "") -> dict[str, object]:
    sql = "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\n"
    if token:
        sql += "SET TRANSACTION SNAPSHOT :'snapshot';\n"
    sql += "SET LOCAL ROLE manager;\n" + INVENTORY + "ROLLBACK;\n"
    raw = docker(*db, *PSQL, "-v", "snapshot=" + token, sql=sql)
    entries = [json.loads(line) for line in raw.splitlines()]
    counts = {row[1]: row[2] for row in entries if row[0] == "table"}
    require(entries and entries[-1] == ["invalid", 0], "invalid inventory objects or owners")
    revision = next((row[1] for row in entries if row[0] == "revision"), None)
    result: dict[str, object] = {"revision": revision, "counts": counts, "tables": len(counts),
                                 "rows": sum(counts.values())}
    for kind in ("seq", "index"):
        values = [row for row in entries if row[0] == kind]
        result[kind + "_count"] = len(values)
        result[kind + "_sha256"] = digest(json.dumps(values).encode())
    validate(result)
    return result


def sync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def publish(staging: Path, directory: Path) -> None:
    if sys.platform == "linux":
        # RENAME_NOREPLACE prevents replacing even an empty directory created concurrently.
        sync_dir(staging)
        libc = ctypes.CDLL(None, use_errno=True)
        require(hasattr(libc, "renameat2"), "Linux renameat2 required")
        if libc.renameat2(-100, os.fsencode(staging), -100, os.fsencode(directory), 1):
            raise OSError(ctypes.get_errno(), "cannot publish backup")
        sync_dir(directory.parent)
    else:
        staging.rename(directory)


def backup(container: str, site: str, directory: Path) -> dict[str, object]:
    require(not os.path.lexists(directory), "backup path exists")
    db = inspect(container, site)
    original = check(db)
    with tempfile.TemporaryDirectory(dir=directory.parent) as tmp:
        staging = Path(tmp)
        with (staging / "management.dump").open("x+b") as stream:
            with snapshot(db) as token:
                report = inventory(db, token)
                docker(*db, "pg_dump", *PG, "-Fc", "--snapshot", token, "--no-acl", "--role=manager",
                       output=stream)
                require(inventory(db, token) == report, "sequence state changed during backup")
            require(check(db) == original and inventory(db) == report, "database changed during backup")
            stream.seek(0)
            require(stream.read(5) == b"PGDMP", "invalid dump format")
            stream.seek(0)
            archive = hashlib.file_digest(stream, "sha256").hexdigest()
            os.fsync(stream.fileno())
        metadata = {"install_id": site, "system_id": original, "archive_sha256": archive,
                    "created_at": datetime.now(timezone.utc).isoformat(), "inventory": report}
        manifest = json.dumps(metadata, sort_keys=True).encode()
        with (staging / "manifest.json").open("xb") as out:
            out.write(manifest)
            out.flush()
            os.fsync(out.fileno())
        publish(staging, directory)
    return {"status": "backed_up", "manifest_sha256": digest(manifest), **report}


def read_manifest(site: str, directory: Path, expected: str) -> dict[str, object]:
    metadata, archive = directory / "manifest.json", directory / "management.dump"
    require(not directory.is_symlink() and all(p.is_file() and not p.is_symlink() for p in (metadata, archive)),
            "expected local backup files")
    require(metadata.stat().st_size <= 1024 * 1024, "manifest too large")
    raw = metadata.read_bytes()
    require(digest(raw) == expected, "manifest digest mismatch")
    data = json.loads(raw)
    require(isinstance(data, dict) and data.get("install_id") == site, "incorrect install ID")
    with archive.open("rb") as stream:
        require(hashlib.file_digest(stream, "sha256").hexdigest() == data.get("archive_sha256"),
                "archive digest mismatch")
    validate(data.get("inventory"))
    require(isinstance(data.get("system_id"), str) and data["system_id"].isdigit(), "invalid manifest")
    return data


def restore(container: str, site: str, directory: Path, expected: str, *,
            approved_origin: str | None = None) -> dict[str, object]:
    if approved_origin is not None:
        require(approved_origin != site and bool(re.fullmatch("[a-f0-9]{32}", approved_origin)),
                "distinct approved origin required")
    data = read_manifest(approved_origin if approved_origin is not None else site, directory, expected)
    archive = directory / "management.dump"
    with tempfile.TemporaryFile() as stream:
        with archive.open("rb") as source:
            shutil.copyfileobj(source, stream)
        stream.seek(0)
        require(stream.read(5) == b"PGDMP", "invalid archive format")
        stream.seek(0)
        require(hashlib.file_digest(stream, "sha256").hexdigest() == data.get("archive_sha256"),
                "archive digest mismatch")
        stream.seek(0)
        db = inspect(container, site)
        candidate = check(db, str(data["system_id"]))
        docker(*db, "pg_restore", *PG, "--exit-on-error", "--single-transaction", "--no-owner",
               "--no-acl", "--role=manager", source=stream)
    require(check(db) == candidate, "candidate identity changed")
    report = inventory(db)
    require(report == data["inventory"], "restored inventory differs")
    return {"status": "verified", "manifest_sha256": expected, **report}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("backup", "restore"):
        command = commands.add_parser(action, allow_abbrev=False)
        command.add_argument("--container", required=True)
        command.add_argument("--install-id", required=True)
        command.add_argument("--directory", type=Path, required=True)
        if action == "restore":
            command.add_argument("--manifest-sha256", required=True)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        require(bool(re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", args.container)), "invalid container")
        require(bool(re.fullmatch("[a-f0-9]{32}", args.install_id)), "invalid install ID")
        if args.action == "backup":
            result = backup(args.container, args.install_id, args.directory)
        else:
            result = restore(args.container, args.install_id, args.directory, args.manifest_sha256)
        print(json.dumps({key: value for key, value in result.items() if key != "counts"}))
        return 0
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        print("Management backup:", str(exc) if isinstance(exc, ValueError) else type(exc).__name__,
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
