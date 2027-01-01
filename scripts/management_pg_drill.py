"""Run a disposable single-engine PG16 failover rehearsal; never accepts an existing database."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time

from management_pg_lab import Lab, require

SYNC = """
SELECT count(*) = 1 AND bool_and(application_name = 'lab_replica' AND usename = 'lab_stream'
  AND state = 'streaming' AND sync_state = 'sync')
FROM pg_stat_replication;
"""
ACK = """
SET statement_timeout = '15s';
SET synchronous_commit = 'remote_apply';
SET ROLE manager;
BEGIN;
INSERT INTO rehearsal.confirmed VALUES (1, :'marker');
COMMIT;
BEGIN;
INSERT INTO rehearsal.confirmed VALUES (2, :'marker');
COMMIT;
BEGIN;
INSERT INTO rehearsal.confirmed VALUES (3, :'marker');
COMMIT;
RESET ROLE;
SELECT current_setting('synchronous_commit'), system_identifier, pg_current_wal_flush_lsn()
FROM pg_control_system();
"""
CAUGHT_UP = """
SELECT pg_is_in_recovery() AND current_setting('transaction_read_only') = 'on'
  AND (SELECT system_identifier FROM pg_control_system()) = :'system'::bigint
  AND NOT pg_is_wal_replay_paused()
  AND pg_last_wal_receive_lsn() >= :'barrier'::pg_lsn
  AND pg_last_wal_replay_lsn() >= pg_last_wal_receive_lsn()
  AND (SELECT array_agg(seq ORDER BY seq) = ARRAY[1,2,3] AND bool_and(marker = :'marker')
       FROM rehearsal.confirmed);
"""
SCHEMA = """
SELECT (SELECT count(*) FROM pg_tables WHERE schemaname = 'public') = 84
  AND (SELECT version_num FROM public.alembic_version) = '20261231_61'
  AND NOT EXISTS (SELECT FROM public.users);
"""


@dataclass(frozen=True)
class Proof:
    system: str
    barrier: str
    marker: str


def read_schema(path: Path) -> bytes:
    if not (path.is_absolute() and path.resolve() == path and path.name == "empty.dump"
            and path.is_file() and path.stat().st_nlink == 1 and path.stat().st_size <= 8 * 1024**2):
        raise ValueError("expected a local management empty.dump")
    with path.open("rb") as source:
        archive = source.read(8 * 1024**2 + 1)
    if not archive.startswith(b"PGDMP") or len(archive) > 8 * 1024**2:
        raise ValueError("invalid management schema archive")
    return archive


def restore_schema(rig: Lab, cid: str, archive: bytes) -> None:
    # Restore metadata and the release revision only. Never import the table data of the application.
    for options in [("--schema-only",), ("--data-only", "--schema=public", "--table=alembic_version")]:
        rig.docker("exec", "-i", "--user", "postgres", cid, "pg_restore", "-U", "postgres",
                   "-d", "management", "--single-transaction", "--exit-on-error", "--no-owner",
                   "--no-acl", "--role=manager", *options, data=archive, timeout=90)
    require(rig.query("primary", SCHEMA) == "t", "management schema mismatch")


def initialize(rig: Lab, archive: bytes | None) -> None:
    rig.setup()
    rig.start("primary")
    rig.require_network({"primary"})
    cid = rig.verify_container("primary")
    rig.query("primary", r"""
        \getenv password LAB_AUTH
        CREATE ROLE lab_stream LOGIN REPLICATION PASSWORD :'password';
        CREATE ROLE manager LOGIN;
        CREATE DATABASE management OWNER manager;
    """, database="postgres", auth=True)
    rig.docker("exec", "--user", "postgres", cid, "sh", "-ec",
               """echo 'host replication lab_stream samenet scram-sha-256' >> "$PGDATA/pg_hba.conf" """)
    require(rig.query("primary", "SELECT pg_reload_conf() AND NOT pg_is_in_recovery() "
                      "AND current_setting('server_version_num')::int / 10000 = 16;") == "t",
            "expected a PG16 primary")
    if archive:
        restore_schema(rig, cid, archive)
    rig.query("primary", """
        SET ROLE manager;
        CREATE SCHEMA rehearsal;
        CREATE TABLE rehearsal.confirmed(seq integer PRIMARY KEY, marker text NOT NULL);
    """)
    rig.start("candidate")
    rig.require_network({"primary", "candidate"})


def caught_up(rig: Lab, proof: Proof) -> bool:
    return rig.query("candidate", CAUGHT_UP, variables=vars(proof)) == "t"


def confirm_sync(rig: Lab) -> Proof:
    deadline = time.monotonic() + 45
    while rig.query("primary", SYNC) != "t":
        require(time.monotonic() < deadline, "replica failed to enter synchronous streaming")
        time.sleep(0.3)
    marker = secrets.token_hex(16)
    fields = rig.query("primary", ACK, variables={"marker": marker}).split("|")
    require(len(fields) == 3 and fields[0] == "remote_apply" and fields[1].isdigit()
            and bool(re.fullmatch("[A-F0-9]+/[A-F0-9]+", fields[2])), "invalid synchronous acknowledgement")
    proof = Proof(fields[1], fields[2], marker)
    require(rig.query("primary", SYNC) == "t", "synchronous streaming lost")
    require(caught_up(rig, proof), "candidate has not applied the committed WAL")
    return proof


def promote(rig: Lab, proof: Proof) -> None:
    rig.require_fenced()
    require(caught_up(rig, proof), "candidate did not prove recovery of the acknowledged transactions")
    rig.require_fenced()
    require(rig.query("candidate", "SELECT pg_promote(true, 20);") == "t", "promotion failed")


def verify_reconnect(rig: Lab, proof: Proof, schema: bool) -> None:
    rig.require_fenced()
    require(rig.query("candidate", """
        SELECT NOT pg_is_in_recovery() AND current_setting('transaction_read_only') = 'off'
          AND (SELECT system_identifier FROM pg_control_system()) = :'system'::bigint
          AND (SELECT array_agg(seq ORDER BY seq) = ARRAY[1,2,3] AND bool_and(marker = :'marker')
               FROM rehearsal.confirmed);
    """, variables=vars(proof)) == "t", "new primary could not recover the confirmed records")
    if schema:
        require(rig.query("candidate", SCHEMA) == "t", "management schema did not survive promotion")
    rig.query("candidate", """
        SET ROLE manager;
        INSERT INTO rehearsal.confirmed VALUES (4, :'marker');
    """, variables=vars(proof))
    require(rig.query("candidate", """
        SET ROLE manager;
        SELECT array_agg(seq ORDER BY seq) = ARRAY[1,2,3,4] AND bool_and(marker = :'marker')
          FROM rehearsal.confirmed;
    """, variables=vars(proof)) == "t", "new connection could not read the fourth commit")
    rig.require_fenced()


def rehearse(rig: Lab, archive: bytes | None, result: dict) -> None:
    result["stage"] = "initialize"
    initialize(rig, archive)
    result["stage"] = "replicate"
    proof = confirm_sync(rig)
    result.update(stage="fence", acknowledged=3, sync_commit="remote_apply", streaming=True)
    start = time.monotonic()
    rig.fence()
    result.update(stage="promote", old_primary_fenced=True)
    promote(rig, proof)
    promoted = time.monotonic()
    result.update(stage="reconnect", replay_verified=True)
    verify_reconnect(rig, proof, archive is not None)
    result.update(recovered=3, reconnect_write_verified=True, single_writer=True,
                  management_tables=84 if archive else 0,
                  promotion_ms=round((promoted - start) * 1000),
                  failover_ms=round((time.monotonic() - start) * 1000))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--image", required=True)
    parser.add_argument("--schema", type=Path)
    args = parser.parse_args(argv)
    result = {"status": "failed", "stage": "preflight", "scope": "local_lab", "cleanup_verified": False}
    start = time.monotonic()
    try:
        archive = read_schema(args.schema) if args.schema else None
        rig = Lab(args.image)
        try:
            rehearse(rig, archive, result)
        finally:
            stage = result["stage"]
            result["stage"] = "cleanup"
            rig.cleanup()
            result.update(cleanup_verified=True, stage=stage)
        result.update(status="passed", stage="complete")
    except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
        result["error"] = type(exc).__name__
    result["elapsed_ms"] = round((time.monotonic() - start) * 1000)
    print(json.dumps(result, sort_keys=True))
    return int(result["status"] != "passed")


if __name__ == "__main__":
    sys.exit(main())
