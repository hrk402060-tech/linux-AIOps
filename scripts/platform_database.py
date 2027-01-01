"""External PostgreSQL transfers to a separate, empty database."""
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
from typing import BinaryIO

import management_backup as native
import platform_requests as requests
import platform_setup as platform
import platform_site as site
import platform_snapshot as snapshot
import platform_snapshot_runtime as runtime
from platform_layout import connection, database_config, require

FORMAT = "platform-external-pg16-v1"
PSQL = ("psql", "-w", "-XAtq", "-v", "ON_ERROR_STOP=1")
CHECK = """
SELECT d.oid, current_setting('server_version_num')::int/10000,
       (SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()),
       (SELECT count(*) FROM pg_class WHERE relnamespace='public'::regnamespace)
       + (SELECT count(*) FROM pg_type WHERE typnamespace='public'::regnamespace)
       + (SELECT count(*) FROM pg_proc WHERE pronamespace='public'::regnamespace)
FROM pg_database d JOIN pg_roles u ON d.datdba=u.oid
WHERE d.datname=current_database() AND u.rolname=current_user AND NOT d.datistemplate
 AND NOT (u.rolsuper OR u.rolcreatedb OR u.rolcreaterole OR u.rolreplication OR u.rolbypassrls)
 AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member=u.oid)
 AND NOT pg_is_in_recovery() AND current_schema()='public'
 AND NOT EXISTS (SELECT FROM pg_namespace WHERE nspname NOT IN ('public','information_schema')
                 AND nspname !~ '^pg_')
 AND NOT EXISTS (SELECT FROM pg_extension WHERE extname<>'plpgsql')
 AND NOT EXISTS (SELECT FROM pg_stat_activity WHERE datid=d.oid AND pid<>pg_backend_pid())
 AND NOT EXISTS (SELECT FROM pg_prepared_xacts WHERE database=current_database());
"""


def separate(source: dict, target: dict) -> None:
    require(source["database"] != target["database"] and source["user"] != target["user"],
            "use a separate empty database and a dedicated owner")


def source_config(home: Path, state: dict, cfg: dict) -> dict:
    require(state["mode"] == "multi" and state["phase"] == "ready", "running external site required")
    env = dict(line.split("=", 1) for line in (home / "backend.env").read_text().splitlines() if "=" in line)
    require(env.get("PGSSLMODE") == "verify-full" and env.get("PGSSLROOTCERT") == "/opt/site-ca.pem",
            "external database requires TLS verification")
    data = dict(host=env["PGHOST"], port=int(env["PGPORT"]), database=env["PGDATABASE"],
                user=env["PGUSER"], password=env["PGPASSWORD"], database_oid=state.get("database_oid", 16384))
    if state.get("lab"):
        data["lab_link"] = cfg["networks"]["private"]["name"]
    result = database_config(json.dumps(data))
    if "database_oid" not in state:
        result.pop("database_oid")
    return result


@contextmanager
def client(home: Path, data: dict, ca: Path, image: str) -> Iterator[Callable]:
    require(ca.is_file() and ca.resolve() == ca and ca.stat().st_nlink == 1, "invalid database CA")
    require(re.fullmatch(site.IMAGE, image), "invalid PostgreSQL client image")
    network = data.get("lab_link", "bridge")
    if network != "bridge":
        require(re.fullmatch("ops-lab-[a-f0-9]{16}", network), "invalid test database network")
        fmt = '{{.Internal}} {{index .Labels "io.workposition.db-lab"}}'
        require(platform.docker("network", "inspect", "--format", fmt, network) == "true " + network,
                "unverified database test network")
    with tempfile.TemporaryDirectory(dir=home) as private:
        envfile = Path(private) / "client.env"
        settings = {**connection(data, ""), "PGCONNECT_TIMEOUT": "8", "PGTARGETSESSIONATTRS": "read-write"}
        envfile.write_text("".join(f"{k}={v}\n" for k, v in settings.items()), encoding="utf8")
        envfile.chmod(0o600)
        prefix = ("run", "--rm", "--pull=never", "-i", "--network", network, "--read-only",
                  "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                  "--env-file", str(envfile), "--mount", f"type=bind,src={ca},dst=/opt/site-ca.pem,readonly",
                  "--entrypoint")

        def invoke(sql: str | None, cmd: tuple[str, ...] = PSQL, *, src: BinaryIO | None = None,
                   dest: BinaryIO | None = None) -> str:
            return runtime.docker(*prefix, cmd[0], image, *cmd[1:], query=sql, src=src, dest=dest, timeout=1800)

        yield invoke


def check(query: Callable, data: dict, *, empty: bool) -> int:
    row = query(CHECK).split("|")
    require(len(row) == 4 and row[0].isdigit() and row[1:3] == ["16", "t"] and row[3].isdigit(),
            "database must be a dedicated idle PG16 database with verified TLS")
    oid = int(row[0])
    require(oid >= 16384 and oid == data.get("database_oid", oid), "database OID changed")
    if empty:
        require(row[3] == "0", "target database must be empty")
    else:
        require(query(snapshot.POLICY) == "t", "schema, administrator or job check failed")
    return oid


def inventory(query: Callable) -> dict:
    report = snapshot.inventory_report(query(native.INVENTORY.replace("'manager'::regrole", "current_user::regrole")))
    with tempfile.TemporaryFile() as out:
        query(snapshot.CONTENT, dest=out)
        out.seek(0)
        report["content_sha256"] = file_digest(out, "sha256").hexdigest()
    return report


def fingerprint(data: dict) -> str:
    public = {k: data[k] for k in ("host", "port", "database", "user")}
    return sha256(json.dumps(public, sort_keys=True).encode()).hexdigest()


def backup(root: Path, state: dict, data: dict, query: Callable) -> dict:
    oid = check(query, data, empty=False)
    before = inventory(query)
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        stage = Path(tmp)
        with (stage / "platform.dump").open("x+b") as out:
            os.fchmod(out.fileno(), 0o600)
            query(None, ("pg_dump", "-w", "-Fc", "--no-acl", "--no-owner"), dest=out)
            os.fsync(out.fileno())
            out.seek(0)
            require(out.read(5) == b"PGDMP", "invalid database archive")
            out.seek(0)
            pin = file_digest(out, "sha256").hexdigest()
        require(check(query, data, empty=False) == oid and inventory(query) == before, "source changed")
        stamp = requests.now()
        key = secrets.token_hex(16)
        manifest = {"format": FORMAT, "project": state["project"], "database_oid": oid,
                    "source": fingerprint(data), "archive_sha256": pin, "created_at": stamp, "inventory": before}
        raw = json.dumps(manifest, sort_keys=True).encode()
        platform.write(stage / "manifest.json", raw)
        native.publish(stage, root / key)
    return {"id": key, "created_at": stamp, **snapshot.summary(sha256(raw).hexdigest(), before)}


def restore(root: Path, state: dict, data: dict, query: Callable, target: dict, point: dict) -> dict:
    separate(data, target)
    require(re.fullmatch(requests.IDENT, point["id"]), "invalid backup point")
    with tempfile.TemporaryFile() as stream:
        manifest = snapshot.read_archive(root / point["id"], point["manifest_sha256"], state, stream,
                                         archive_format=FORMAT)
        require(manifest["source"] == fingerprint(data) and
                manifest["database_oid"] == data.get("database_oid", manifest["database_oid"]),
                "wrong database source")
        check(query, target, empty=True)
        query(None, ("pg_restore", "-w", "--exit-on-error", "--single-transaction", "--no-owner", "--no-acl",
                     "-d", target["database"]), src=stream)
        require(check(query, target, empty=False) == target["database_oid"], "database changed after restore")
        require(inventory(query) == manifest["inventory"], "restored inventory differs; keep target isolated")
        revoked = int(query(snapshot.REVOKE))
        require(query("SELECT count(*) FROM auth_sessions WHERE revoked_at IS NULL;") == "0", "session revoke failed")
        return {"status": "verified", "point": point["id"], "tables": point["tables"],
                "rows": point["rows"], "revoked_sessions": revoked, "activated": False}
