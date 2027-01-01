"""Additive schema upgrades on a verified copy, never on the original volume."""
from hashlib import file_digest
import json
from pathlib import Path
import secrets
import tempfile

import management_backup as native
import platform_setup as platform
import platform_snapshot as snap
import platform_snapshot_runtime as runtime
from platform_layout import require

TABLES = {"20261230_58": "knowledge_sync_rounds", "20261230_59": "kubernetes_operations",
          "20261231_60": "kubernetes_helm_revisions", "20261231_61": "kubernetes_helm_adoptions"}
REVISIONS = ("20261120_57", *TABLES)
HEAD = REVISIONS[-1]


def path(source: str, dest: str) -> tuple[str, ...]:
    require(source in REVISIONS and dest == HEAD, "unsupported database migration path")
    return REVISIONS[REVISIONS.index(source) + 1:]


def permit(state: dict, source: str, expected: str | None) -> None:
    require(source == expected and path(source, HEAD), "supply the current revision with --from-schema")
    require(state["mode"] == "single" and not state.get("candidate") and not state.get("previous"),
            "requires a single-host site without an open recovery")


def check_upgrade(before: dict, after: dict) -> None:
    steps = path(before["revision"], after["revision"])
    additions = {TABLES[rev]: 0 for rev in steps}
    require(len(before["counts"]) == 84 - len(steps) and before["counts"].get("alembic_version") == 1
            and not set(additions).intersection(before["counts"])
            and after["counts"] == {**before["counts"], **additions}, "unexpected migrated data")


def identity(cid: str, revision: str) -> str:
    row = snap.sql(cid, snap.CHECK).split("|")
    require(len(row) == 5 and row[0].isdigit() and row[1:4] == ["16", "0", "0"], "original database in use")
    require(snap.sql(cid, "SELECT version_num FROM public.alembic_version;") == revision,
            "database revision changed")
    return row[0]


def original(cid: str, revision: str) -> dict:
    instructions = native.INVENTORY.replace("'manager'::regrole", "'platform'::regrole")
    rows = [json.loads(v) for v in snap.sql(cid, instructions).splitlines()]
    require(rows[-1] == ["invalid", 0] and ["revision", revision] in rows, "invalid database objects")
    data = snap.CONTENT.replace("WHERE schemaname='public' ORDER BY",
                                "WHERE schemaname='public' AND tablename<>'alembic_version' ORDER BY")
    require(data != snap.CONTENT, "cannot filter the schema version table")
    with tempfile.TemporaryFile() as out:
        runtime.docker("exec", "-i", cid, *snap.PSQL, query=data, dest=out, timeout=1800)
        out.seek(0)
        return {"revision": revision, "counts": {r[1]: r[2] for r in rows if r[0] == "table"},
                "seq": [r for r in rows if r[0] == "seq"], "digest": file_digest(out, "sha256").hexdigest()}


def preserved(before: dict, after: dict) -> None:
    require(all(before[key] == after[key] for key in ("seq", "digest")),
            "migration changed existing data or sequence values")


def plan(image: str, source: str) -> str:
    versions = platform.ROOT / "backend/migrations/versions"
    files = []
    for revision in path(source, HEAD):
        matches = list(versions.glob(revision + "_*.py"))
        require(len(matches) == 1 and matches[0].resolve() == matches[0], "ambiguous migration file")
        files.append(matches[0])
    run = ("run", "--rm", "--network", "none", "--pull=never", "--read-only")
    hashes = platform.docker(*run, "--entrypoint", "sha256sum", image,
                             *["/app/migrations/versions/" + p.name for p in files])
    require([row.split()[0] for row in hashes.splitlines()] == [platform.digest(f) for f in files],
            "candidate migration files differ")
    sql = platform.docker(*run, "-e", "DATABASE_URL=postgresql+psycopg:///",
                          "--entrypoint", "alembic", image, "-c", "alembic.ini",
                          "upgrade", source + ":head", "--sql")
    require(sql.startswith("BEGIN;") and sql.endswith("COMMIT;") and HEAD in sql, "invalid migration plan")
    return sql


def clone(home: Path, state: dict, cid: str, source: str, ddl: str) -> tuple[str, str, str]:
    image = runtime.verify_source(home, state, cid)
    old_id = identity(cid, source)
    before = original(cid, source)
    with tempfile.TemporaryFile() as dump:
        runtime.docker("exec", cid, "pg_dump", *snap.PG, "-Fc", "--no-acl", dest=dump, timeout=1800)
        dump.seek(0)
        require(identity(cid, source) == old_id and original(cid, source) == before, "source changed during copy")
        with runtime.candidate(home, state, image) as (target, volume):
            system = snap.identity(target, idle=True, empty=True)
            require(system != old_id, "duplicate source identity")
            runtime.docker("exec", "-i", target, "pg_restore", *snap.PG, "--exit-on-error", "--single-transaction",
                           "--no-owner", "--no-acl", src=dump, timeout=1800)
            require(original(target, source) == before, "pre-migration copy mismatch")
            snap.sql(target, ddl)
            require(snap.identity(target, idle=True) == system, "candidate changed")
            check_upgrade(before, snap.inventory(target))
            preserved(before, original(target, HEAD))
            require(identity(cid, source) == old_id and original(cid, source) == before, "source changed")
            snap.clear_sessions(target)
    return volume, system, old_id


def activate(home: Path, state: dict, cfg: dict, proposed: dict, source: str, ddl: str,
             previous: dict, release: str) -> dict:
    import platform_requests as requests
    import platform_rollout as rollout
    import platform_site as site

    cid = site.containers(state)["postgres"]
    volume, system, original_id = clone(home, state, cid, source, ddl)
    journal = home / rollout.JOURNAL
    record = site.read(journal)
    record.update(action="migrate", system_id=original_id, revision=source)
    site.replace(journal, record)
    site.compose(home, state, "stop", "--timeout", "60", "postgres")
    site.compose(home, state, "rm", "-f", "postgres")
    state.setdefault("retained", []).append(site.active_volume(state))
    state["migration"] = {"id": secrets.token_hex(16), "from": source, "to": HEAD,
                          "previous_release": previous["release"], "original_system_id": original_id}
    state.pop("rollback", None)
    state.update(active_volume=volume, release=release)
    proposed["volumes"]["database"] = site.mapping(state, volume)
    requests.mount(home, state, proposed)
    rollout.set_config(home, state, proposed)
    rollout.up(home, state, "postgres")
    cid = site.containers(state)["postgres"]
    runtime.verify_source(home, state, cid)
    rollout.authorize_database(cid, system)
    site.replace(journal, {"state": state, "compose": proposed, "action": "migrate",
                           "system_id": system, "forward": True})
    rollout.up(home, state)
    site.running(home, state, proposed)
    return {"release": release, "schema": HEAD, "original_volume_retained": True}
