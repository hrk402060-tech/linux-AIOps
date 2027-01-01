"""Read-only recognition of the original Compose bind-mount installation."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from typing import BinaryIO

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from platform_layout import require, unique
import platform_setup as platform
import platform_site as site

PROJECTS = ("linux-vuln-sentinel", "linux-aiops-platform")
PG = ("-h", "/var/run/postgresql", "-p", "5432", "-w", "-U", "sentinel", "-d", "sentinel")
PSQL = ("psql", *PG, "-XAtq", "-v", "ON_ERROR_STOP=1")
DETAIL = ('{"id":{{json .Id}},"image":{{json .Image}},"name":{{json .Name}},'
          '"project":{{json (index .Config.Labels "com.docker.compose.project")}},'
          '"service":{{json (index .Config.Labels "com.docker.compose.service")}},'
          '"healthy":{{json .State.Health.Status}},"privileged":{{json .HostConfig.Privileged}},'
          '"mounts":{{json .Mounts}},"ports":{{json .HostConfig.PortBindings}},'
          '"networks":{{json .NetworkSettings.Networks}}}')
VOLUME = ('{"name":{{json .Name}},"driver":{{json .Driver}},"options":{{json .Options}},'
          '"project":{{json (index .Labels "com.docker.compose.project")}},'
          '"key":{{json (index .Labels "com.docker.compose.volume")}}}')
IDENTITY = """
SELECT current_setting('server_version_num')::int/10000,
       (SELECT version_num FROM public.alembic_version),
       (SELECT count(*) FROM pg_tables WHERE schemaname='public'), system_identifier
FROM pg_control_system()
WHERE current_database()='sentinel' AND current_user='sentinel' AND NOT pg_is_in_recovery()
  AND NOT EXISTS (SELECT FROM pg_namespace WHERE nspname NOT IN ('public','information_schema')
                  AND nspname !~ '^pg_')
  AND EXISTS (SELECT FROM pg_database WHERE datname=current_database() AND datdba='sentinel'::regrole)
  AND to_regclass('public.platform_data_jobs') IS NOT NULL AND to_regclass('public.users') IS NOT NULL
  AND to_regclass('public.kubernetes_operations') IS NOT NULL
"""
BACKEND = """import os, sys, psycopg
from sqlalchemy.engine import make_url
url = make_url(os.environ['DATABASE_URL'])
if (url.drivername != 'postgresql+psycopg' or url.host != 'postgres' or url.port not in (None, 5432)
        or url.database != 'sentinel' or url.username != 'sentinel' or url.query):
    sys.exit(1)
with psycopg.connect(host=url.host, port=5432, dbname=url.database, user=url.username, password=url.password,
                     connect_timeout=5, options='-c statement_timeout=5000 -c default_transaction_read_only=on') as db:
    print('|'.join(map(str, db.execute(sys.argv[1]).fetchone())))
"""


class UnsafePaths(ValueError):
    def __init__(self, issues: list[dict]) -> None:
        super().__init__("untrusted legacy path")
        self.issues = issues


def permissions(meta: os.stat_result) -> list[str]:
    reasons = []
    if meta.st_uid != 0:
        reasons.append("non_root_owner")
    if meta.st_mode & stat.S_IWGRP:
        reasons.append("group_writable")
    if meta.st_mode & stat.S_IWOTH:
        reasons.append("world_writable")
    return reasons


def check_paths(home: Path, paths: tuple[str, ...]) -> None:
    issues, invalid = [], set()
    for rel in paths:
        path = home / rel
        if any(parent in invalid for parent in path.parents):
            continue
        reasons = []
        try:
            meta = path.lstat()
        except OSError as exc:
            invalid.add(path)
            reasons.append("missing" if isinstance(exc, FileNotFoundError) else "unreadable")
        else:
            valid_type = stat.S_ISREG if path.suffix in (".html", ".ini", ".conf") and rel != "." else stat.S_ISDIR
            if not valid_type(meta.st_mode):
                invalid.add(path)
                reasons.append("symlink" if stat.S_ISLNK(meta.st_mode) else "wrong_type")
            reasons.extend(permissions(meta))
        if reasons:
            issues.append({"path": rel, "reasons": reasons})
    if issues:
        raise UnsafePaths(issues)


def check_contents(home: Path, mounts: tuple[str, ...]) -> None:
    # Only disclose the mount root. Do not descend into links or untrusted directories.
    issues = []
    for rel in mounts:
        root = home / rel
        reasons: set[str] = set()
        try:
            pending = [root] if stat.S_ISDIR(root.lstat().st_mode) else []
            while pending:
                for entry in pending.pop().iterdir():
                    meta = entry.lstat()
                    if stat.S_ISLNK(meta.st_mode):
                        reasons.add("symlink")
                    elif not (stat.S_ISREG(meta.st_mode) or stat.S_ISDIR(meta.st_mode)):
                        reasons.add("wrong_type")
                    elif unsafe := permissions(meta):
                        reasons.update(unsafe)
                    elif stat.S_ISDIR(meta.st_mode):
                        pending.append(entry)
        except OSError:
            reasons.add("unreadable")
        if reasons:
            issues.append({"path": rel, "reasons": sorted(reasons)})
    if issues:
        raise UnsafePaths(issues)


def validate_home(home: Path) -> None:
    require(home.is_absolute() and home.is_dir() and home.resolve() == home
            and not any(os.path.lexists(home / f) for f in ("state.json", "compose.json")),
            "expected a separate legacy site")
    check_paths(home, (".", "backend", "backend/src", "backend/migrations",
                       "frontend", "frontend/dist", "frontend/dist/index.html"))


def validate_mounts(home: Path, project: str, role: str, mounts: list[dict]) -> None:
    expected = {"backend": {"/app/src": "backend/src", "/app/migrations": "backend/migrations"},
                "frontend": {"/usr/share/nginx/html": "frontend/dist"}, "postgres": {}}[role]
    optional = {"backend": {"/app/alembic.ini": "backend/alembic.ini"},
                "frontend": {"/etc/nginx/conf.d/default.conf": "frontend/nginx.conf"}, "postgres": {}}[role]
    volumes = {"postgres": {"/var/lib/postgresql/data": PROJECTS[0] + "_postgres_data"},
               "backend": {"/var/lib/linux-ops": project + "_platform_storage"}, "frontend": {}}[role]
    seen = set()
    for row in mounts:
        dest = row["Destination"]
        require(dest not in seen, "ambiguous legacy mount")
        seen.add(dest)
        if dest in volumes:
            require(row["Type"] == "volume" and row["RW"] and row["Name"] == volumes[dest], "wrong legacy volume")
            continue
        require(row["Type"] == "bind" and row["RW"] is False, "read-only legacy bind mounts required")
        src = Path(row["Source"])
        if role == "backend" and dest == "/opt/platform-runtime":
            require(src.parent == home / "backend" and re.fullmatch(r"runtime-deps-[a-f0-9]{7,40}", src.name),
                    "unexpected legacy runtime")
        else:
            path = expected.get(dest) or optional.get(dest)
            require(path and src == home / path, "unexpected legacy bind mount")
    require(seen >= set(expected) | set(volumes), "incomplete legacy mounts")


def validate(home: Path, project: str, ids: dict, details: dict) -> None:
    require(project in PROJECTS and set(details) == set(ids) == {"frontend", "backend", "postgres"},
            "unexpected legacy services")
    networks = set()
    for role, info in details.items():
        require(info["project"] == project and info["service"] == role and info["id"] == ids[role]
                and info["name"] == f"/{project}-{role}-1" and re.fullmatch(site.IMAGE, info["image"])
                and info["healthy"] == "healthy" and not info["privileged"]
                and (role == "frontend" or not info["ports"]), "unhealthy or unexpected legacy service")
        validate_mounts(home, project, role, info["mounts"])
        require(len(info["networks"]) == 1, "unexpected legacy network")
        name, link = next(iter(info["networks"].items()))
        require(name in {project + "_sentinel_internal", project + "_default"}
                and re.fullmatch("[0-9a-f]{64}", link["NetworkID"]), "unexpected legacy bridge")
        networks.add((name, link["NetworkID"]))
    require(len(networks) == 1, "inconsistent legacy networks")


def identity(ids: dict) -> str:
    sql = "BEGIN READ ONLY; SET LOCAL statement_timeout='5s';" + IDENTITY + ";ROLLBACK;"
    db = platform.docker("exec", ids["postgres"], *PSQL, "-c", sql)
    require(re.fullmatch(r"16\|20261231_61\|84\|[0-9]{1,20}", db), "unsupported legacy PG16 database")
    reported = platform.docker("exec", ids["backend"], "python", "-B", "-c", BACKEND, IDENTITY)
    require(db == reported, "backend and legacy database identities differ")
    return db


def discover(home: Path, project: str) -> tuple[dict, str]:
    validate_home(home)
    ids = site.containers({"project": project})
    info = {role: json.loads(platform.docker("inspect", "--format", DETAIL, cid)) for role, cid in ids.items()}
    validate(home, project, ids, info)
    mounts = tuple(Path(m["Source"]).relative_to(home).as_posix() for row in info.values()
                   for m in row["mounts"] if m["Type"] == "bind")
    check_paths(home, mounts)
    check_contents(home, mounts)
    for owner, key in ((PROJECTS[0], "postgres_data"), (project, "platform_storage")):
        name = owner + "_" + key
        volume = json.loads(platform.docker("volume", "inspect", "--format", VOLUME, name))
        require(volume["name"] == name and volume["driver"] == "local" and not volume["options"]
                and volume["project"] == owner and volume["key"] == key, "legacy volume owner mismatch")
    fingerprint = {"home": str(home), "project": project, "ids": ids, "database": identity(ids),
                   "index": platform.digest(home / "frontend/dist/index.html")}
    return ids, hashlib.sha256(json.dumps(fingerprint, sort_keys=True).encode()).hexdigest()


def maintain(args: argparse.Namespace) -> dict:
    base = {"project": args.project, "mode": "legacy"}
    try:
        validate_home(args.home)
        with site.locked(args.home):
            before = discover(args.home, args.project)
            if args.action == "legacy-status":
                return {**base, "phase": "verified", "trusted": True, "schema": "20261231_61", "pg_major": 16,
                        "confirmation": before[1], "operations": ["legacy-backup"]}
            require(args.action == "legacy-backup" and args.confirm == before[1], "wrong legacy site confirmation")
            import platform_legacy_archive as archive

            return {**base, "schema": "20261231_61", "pg_major": 16,
                    **archive.backup(args.home, args.project, before, args.output)}
    except UnsafePaths as exc:
        if args.action != "legacy-status":
            raise ValueError("untrusted legacy path; run legacy-status for diagnostics") from exc
        return {**base, "phase": "blocked", "trusted": False, "path_issues": exc.issues, "operations": []}


def stage_point(directory: Path, expected: str, stream: BinaryIO) -> dict[str, int]:
    import postgres_restore_drill as drill

    site.private(directory)
    require(re.fullmatch("[0-9a-f]{64}", expected) and directory.is_dir()
            and {p.name for p in directory.iterdir()} == {"management.dump", "manifest.json", "counts.txt"},
            "invalid legacy archive directory or digest")
    manifest, counts, dump = (directory / f for f in ("manifest.json", "counts.txt", "management.dump"))
    for path in (manifest, counts, dump):
        site.private(path)
        require(path.is_file(), "regular archive file required")
    require(max(manifest.stat().st_size, counts.stat().st_size) < 65536, "invalid legacy metadata size")
    data = manifest.read_bytes()
    require(hashlib.sha256(data).hexdigest() == expected, "legacy manifest digest mismatch")
    meta = json.loads(data, object_pairs_hook=unique)
    raw = counts.read_bytes()
    require(meta["format"] == "sentinel-legacy-pg16-v1" and meta["project"] in PROJECTS
            and re.fullmatch("[0-9a-f]{64}", meta["site"]) and meta["revision"] == drill.REVISION
            and hashlib.sha256(raw).hexdigest() == meta["counts_sha256"], "legacy backup format or counts mismatch")
    inventory = drill.parse_inventory(raw.decode())
    require(len(inventory) == meta["tables"] and sum(inventory.values()) == meta["rows"], "invalid legacy inventory")
    with dump.open("rb") as archive:
        shutil.copyfileobj(archive, stream, 1024**2)
    stream.seek(0)
    drill.check_archive(stream, meta["archive_sha256"])
    return inventory


def import_copy(image: str, stream: BinaryIO, counts: dict[str, int]) -> dict:
    import platform_snapshot as snapshot
    import postgres_restore_drill as drill

    # Use a fresh platform role in the isolated tmpfs container. No app or old login settings are mounted.
    with drill.disposable(image) as cid:
        drill.query(cid, "CREATE ROLE platform LOGIN;\nCREATE DATABASE platform OWNER platform;")
        drill.docker("exec", "-i", cid, "psql", "-XAtq", "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", "platform",
                     sql="GRANT EXECUTE ON FUNCTION pg_catalog.pg_control_system() TO platform;")
        original = snapshot.identity(cid, idle=True, empty=True)
        snapshot.docker("exec", "-i", cid, "pg_restore", *snapshot.PG, "--exit-on-error", "--single-transaction",
                        "--no-owner", "--no-acl", src=stream, timeout=1800)
        require(snapshot.identity(cid, idle=True) == original, "unexpected temporary database identity")
        report = snapshot.inventory(cid)
        summary = drill.compare(report["revision"], counts, report["counts"])
        revoked = snapshot.clear_sessions(cid)
        require(snapshot.identity(cid, idle=True) == original, "temporary database no longer usable")
        return {**summary, "status": "verified", "revoked_sessions": revoked, "activated": False}


def rehearse(home: Path, directory: Path, expected: str) -> dict:
    require(not home.is_relative_to(directory) and not directory.is_relative_to(home), "separate archive required")
    site.private(home)
    with site.locked(home), tempfile.TemporaryFile() as stream:
        state, cfg = site.load(home)
        require(state["mode"] == "single" and state["phase"] in ("ready", "detached")
                and not os.path.lexists(home / "maintenance-pending.json"), "stable single-host source site required")
        counts = stage_point(directory, expected, stream)
        api = cfg["services"]["backend"]["image"]
        heads = platform.docker("run", "--network=none", "--rm", "--read-only", "--pull=never",
                                "--entrypoint", "alembic", api, "-c", "alembic.ini", "heads")
        require(heads == "20261231_61 (head)", "incompatible source installation")
        return import_copy(cfg["services"]["postgres"]["image"], stream, counts)


def main(argv: list[str]) -> int:
    cli = argparse.ArgumentParser(description="Rehearse an old backup in a disposable source-compatible database.",
                                  allow_abbrev=False)
    cli.add_argument("action", choices=["rehearse"])
    cli.add_argument("--home", type=Path, required=True, help="Independent trusted single-host source installation")
    cli.add_argument("--archive", type=Path, required=True)
    cli.add_argument("--manifest-sha256", required=True)
    args = cli.parse_args(argv)
    try:
        platform.check_local()
        os.environ["DOCKER_HOST"] = "unix:///var/run/docker.sock"
        print(json.dumps(rehearse(args.home, args.archive, args.manifest_sha256), sort_keys=True))
        return 0
    except (OSError, KeyError, TypeError, AttributeError, RecursionError, ValueError, RuntimeError,
            subprocess.SubprocessError) as exc:
        print("Legacy import rehearsal failed:", type(exc).__name__, file=sys.stderr)
        return 1


if __name__ == "__main__":
    os.umask(0o077)
    sys.exit(main(sys.argv[1:]))
