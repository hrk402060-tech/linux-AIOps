"""Exercise active clients of the multi-volume object store, including a late submit."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sys
from threading import Event
import time
import unittest
from unittest.mock import patch

from test_continuity_run import BASE, Job, uid

sys.path.insert(0, str(BASE / "scripts"))
try:
    import continuity_atomic as migration
    import continuity_objects as store
    from continuity_contract import digest
finally:
    del sys.path[0]


KEYS = [("orders", "current"), ("files", "current")]


def changes(data: bytes) -> dict:
    return {key: data for key in KEYS}


@unittest.skipUnless(sys.platform == "linux", "Linux directory locks and durable publication")
class AtomicMigration(Job):
    def setUp(self) -> None:
        super().setUp()
        self.enterContext(patch.object(store, "mount_identity", lambda path, _: digest(str(path).encode())))
        self.init_group(self.root)

    def init_group(self, root: Path) -> None:
        volume_sets = []
        for role in ("source", "target"):
            roots = {}
            for name, _ in KEYS:
                path = root / f"{role}-{name}"
                path.mkdir(exist_ok=True)
                roots[name] = {"mount": str(path), "mount_sha256": store.mount_identity(path, False)}
            volume_sets.append(roots)
        self.source, self.target = volume_sets
        self.catalog = self.root / "objects.db"
        self.group = store.Group.create(self.catalog, uid(71), self.source)
        self.group.put(changes(b"before"))
        self.plan.update(mode="atomic", catalog=str(self.catalog), group_id=uid(71), generation=1,
                         source=self.source, target=self.target)

    def test_active_readers_writers_and_deletes_across_switch(self) -> None:
        self.assertEqual(self.run_job(check=True), 0, self.stderr.getvalue())
        self.assertFalse(self.job.exists())
        self.group.put({("orders", "old"): b"discard"})
        before = Event()
        after = Event()
        seen: list[int] = []
        original = migration.replicate

        def copy(*args: object) -> object:
            before.set()
            self.assertTrue(after.wait(5))
            return original(*args)

        def writer() -> None:
            self.assertTrue(before.wait(5))
            client = store.Group(self.catalog, uid(71))
            client.put({("orders", "old"): None, ("files", "new"): b"created"})
            for i in range(50):
                client.put(changes(str(i).encode()))
                if i == 4:
                    after.set()
                time.sleep(.002)

        def reader() -> None:
            client = store.Group(self.catalog, uid(71))
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                snapshot = client.read(KEYS)
                self.assertEqual(snapshot[KEYS[0]], snapshot[KEYS[1]])
                if snapshot[KEYS[0]] != b"before":
                    seen.append(int(snapshot[KEYS[0]]))
                if seen and seen[-1] == 49:
                    return
            self.fail("new version was not observed")

        with ThreadPoolExecutor(2) as pool, patch.object(migration, "replicate", copy):
            active = [pool.submit(fn) for fn in (writer, reader)]
            self.assertEqual(self.run_job(), 0, self.stderr.getvalue())
            self.assertFalse(active[0].done())
            for result in active:
                result.result(timeout=12)
        self.assertEqual(seen, sorted(seen))
        self.assertEqual(self.group.read(KEYS), changes(b"49"))
        self.assertEqual(self.group.read([("orders", "old"), ("files", "new")]),
                         {("orders", "old"): None, ("files", "new"): b"created"})
        report = json.loads((self.job / "result.json").read_bytes())
        self.assertEqual((report["status"], report["generation"]), ("atomic_ready", 2))
        self.assertEqual(self.group.describe()["roots"], self.target)
        self.assertEqual(self.run_job(), 1)

    def test_late_writer_cannot_publish_into_the_old_group(self) -> None:
        started, proceed = Event(), Event()
        write = store.stage

        def suspend(roots: dict, rows: dict) -> None:
            write(roots, rows)
            if roots == self.source and not started.is_set():
                started.set()
                self.assertTrue(proceed.wait(5))

        with ThreadPoolExecutor(1) as pool, patch.object(store, "stage", suspend):
            late = pool.submit(self.group.put, changes(b"stale"))
            self.assertTrue(started.wait(5))
            self.assertEqual(self.run_job(), 0, self.stderr.getvalue())
            proceed.set()
            late.result(timeout=5)
        self.assertEqual(self.group.read(KEYS), changes(b"stale"))
        self.assertEqual(self.group.describe()["roots"], self.target)

    def test_bad_target_copy_and_new_authorization_keep_original_writable(self) -> None:
        with patch.object(migration, "replicate", side_effect=OSError("test readback failure")):
            self.assertEqual(self.run_job(), 1)
        self.assertFalse((self.job / "result.json").exists())
        self.group.put(changes(b"after"))
        self.assertEqual(self.group.read(KEYS), changes(b"after"))
        self.assertEqual(self.group.describe()["roots"], self.source)
        self.assertIsNone(self.group.describe()["pending"])

    def test_damaged_object_wrong_mount_nonempty_or_old_epoch_rejected(self) -> None:
        with patch.dict(self.plan, {"generation": 2}):
            self.assertEqual(self.run_job(check=True), 1)
        with patch.dict(self.target["orders"], {"mount_sha256": "0" * 64}):
            self.assertEqual(self.run_job(check=True), 1)
        with patch.dict(self.target, {"orders": self.source["orders"]}):
            self.assertEqual(self.run_job(check=True), 1)
        unrelated = Path(self.target["orders"]["mount"]) / "existing"
        unrelated.write_text("preserve")
        self.assertEqual(self.run_job(check=True), 1)
        self.assertEqual(unrelated.read_text(), "preserve")
        unrelated.unlink()
        blob = Path(self.source["files"]["mount"]) / "objects" / digest(b"before")
        blob.write_bytes(b"broken")
        self.assertEqual(self.run_job(), 1)
        self.assertFalse((self.job / "result.json").exists())

    def test_unavailable_staging_volume_does_not_disable_live_writes(self) -> None:
        def fail(*args: object) -> None:
            bad = Path(self.target["orders"]["mount"]) / "objects" / digest(b"after")
            bad.write_bytes(b"unexpected target")
            self.group.put(changes(b"after"))

        with patch.object(migration, "replicate", fail):
            self.assertEqual(self.run_job(), 1)
        self.assertEqual(self.group.read(KEYS), changes(b"after"))
        self.assertEqual(self.group.describe()["roots"], self.source)

    def test_interrupted_mirror_can_only_be_abandoned_by_exact_batch(self) -> None:
        store.prepare(self.target)
        pending = {"batch": self.plan["batch_id"], "roots": self.target}
        migration.transition(self.group, self.plan, pending, "start", time.monotonic() + 15)
        self.group.put(changes(b"live"))
        with self.assertRaises(ValueError):
            migration.abandon(self.group, uid(99), 1)
        migration.abandon(self.group, self.plan["batch_id"], 1)
        self.assertIsNone(self.group.describe()["pending"])
        self.assertEqual(self.group.read(KEYS), changes(b"live"))
        self.assertEqual(self.group.describe()["roots"], self.source)


@unittest.skipUnless(os.getenv("QA_ATOMIC_ROOT"), "four dedicated Linux mounts required")
class MountedGroup(Job):
    def test_real_mount_switch(self) -> None:
        AtomicMigration.init_group(self, Path(os.environ["QA_ATOMIC_ROOT"]))
        AtomicMigration.test_active_readers_writers_and_deletes_across_switch(self)
        self.group.put(changes(b"post"))
        for item in self.target.values():
            self.assertEqual((Path(item["mount"]) / "objects" / digest(b"post")).read_bytes(), b"post")
        for item in self.source.values():
            self.assertFalse((Path(item["mount"]) / "objects" / digest(b"post")).exists())
