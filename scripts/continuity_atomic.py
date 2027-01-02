"""Move an enrolled group without stopping clients or holding a copy-length writer lock."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import ExitStack
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import time

from continuity_contract import Object, count, digest, encode, identifier, require, timestamp
from continuity_live import lock
import continuity_objects as objects
from continuity_volume_media import MAX_BYTES, MAX_ENTRIES


def validate(plan: Object, output: Path) -> None:
    count(plan["generation"], 2**31 - 1)
    require(identifier(plan["group_id"]) not in (plan["batch_id"], plan["cluster_id"]), "identity overlap")
    roots, target = plan["source"], plan["target"]
    objects.validate_roots(roots)
    objects.validate_roots(target, True)
    require(set(roots) == set(target), "group mismatch")
    mounts = [row for side in (roots, target) for row in side.values()]
    require(len({row["mount_sha256"] for row in mounts}) == len(mounts), "aliased volumes")
    for vol in mounts:
        for path in (Path(plan["catalog"]), output):
            require(not path.is_relative_to(vol["mount"]), "control file on moving volume")


def snapshot(group: objects.Group, plan: Object, pending: Object | None) -> list[tuple[str, str, int]]:
    with group.transaction() as db:
        expected = {"generation": plan["generation"], "roots": plan["source"], "pending": pending}
        require(objects.state(db, group.id) == expected, "stale migration")
        rows = db.execute("SELECT DISTINCT volume,sha,size FROM objects ORDER BY volume,sha LIMIT ?",
                          (MAX_ENTRIES + 1,)).fetchall()
    require(len(rows) <= MAX_ENTRIES and sum(size for _, _, size in rows) <= MAX_BYTES, "group too large")
    return rows


def preflight(plan: Object) -> None:
    validate(plan, Path(plan["output"]))
    group = objects.Group(Path(plan["catalog"]), plan["group_id"])
    rows = snapshot(group, plan, None)
    for volume, target in plan["target"].items():
        size = sum(size for name, _, size in rows if name == volume)
        require(shutil.disk_usage(target["mount"]).free >= size + 65536, "insufficient target space")
    for volume, sha, size in rows:
        require(len(objects.fetch(plan["source"][volume], sha)) == size, "wrong object size")


def replicate(plan: Object, rows: list[tuple[str, str, int]], deadline: float) -> Object:
    for volume, sha, size in rows:
        require(time.monotonic() < deadline, "copy timeout")
        data = objects.fetch(plan["source"][volume], sha)
        require(len(data) == size and objects.save(plan["target"][volume], data) == sha, "copy mismatch")
    return {"snapshot_sha256": digest(encode(rows)), "copied_objects": len(rows),
            "copied_bytes": sum(size for _, _, size in rows)}


def abandon(group: objects.Group, batch_id: str, generation: int) -> None:
    """Clear an interrupted mirror without deleting content or changing the active roots."""
    count(generation, 2**31 - 1)
    before = group.describe()
    pending = before["pending"]
    require(pending is not None and pending["batch"] == identifier(batch_id)
            and before["generation"] == generation, "wrong interrupted migration")
    with ExitStack() as stack:
        objects.validate_roots(before["roots"])
        lock([Path(row["mount"]) for row in before["roots"].values()], stack)
        with group.transaction(True) as db:
            require(objects.state(db, group.id) == before, "migration changed")
            db.execute("UPDATE catalog SET pending=NULL WHERE id=?", (group.id,))


def transition(group: objects.Group, plan: Object, pending: Object, action: str, deadline: float) -> None:
    with group.transaction(True) as db:
        current = objects.state(db, group.id)
        if action == "abort":
            if current["pending"] == pending:
                db.execute("UPDATE catalog SET pending=NULL WHERE id=?", (group.id,))
            return
        require(current["generation"] == plan["generation"] and current["roots"] == plan["source"],
                "stale migration")
        require(datetime.now(timezone.utc) < timestamp(plan["expires_at"]) and time.monotonic() < deadline,
                "approval not active")
        if action == "start":
            require(current["pending"] is None, "other migration active")
            db.execute("UPDATE catalog SET pending=? WHERE id=?", (json.dumps(pending), group.id))
        else:
            require(action == "commit" and current["pending"] == pending, "mirror aborted")
            db.execute("UPDATE catalog SET generation=generation+1,roots=?,pending=NULL WHERE id=?",
                       (json.dumps(plan["target"]), group.id))


def run(plan: Object, output: Path, log: Callable[[str], None]) -> Object:
    group = objects.Group(Path(plan["catalog"]), plan["group_id"])
    pending = {"batch": plan["batch_id"], "roots": plan["target"]}
    deadline = time.monotonic() + plan["timeout_seconds"]
    with ExitStack() as stack:
        lock([Path(row["mount"]) for side in ("source", "target") for row in plan[side].values()], stack)
        validate(plan, output)
        objects.prepare(plan["target"])
        log("enabling_mirror")
        transition(group, plan, pending, "start", deadline)
        try:
            log("copying_snapshot")
            # Since mirror activation, any later write must have read back both copies before publishing.
            stats = replicate(plan, snapshot(group, plan, pending), deadline)
            objects.validate_roots(plan["source"])
            objects.validate_roots(plan["target"])
            log("switching_group")
            transition(group, plan, pending, "commit", deadline)
        finally:
            transition(group, plan, pending, "abort", deadline)
        log("group_switched")
        result = group.describe()
        require(result["generation"] == plan["generation"] + 1 and result["roots"] == plan["target"],
                "group cutover not confirmed")
        return {"status": "atomic_ready", "generation": result["generation"], "group_id": group.id,
                "volumes": sorted(plan["target"]), **stats}
