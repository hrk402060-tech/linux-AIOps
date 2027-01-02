"""Failure paths for approved online QEMU migration; real Linux guest in continuity_qemu_lab."""
from __future__ import annotations

from contextlib import nullcontext, redirect_stderr
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from test_continuity_run import BASE, Job, cli, uid

sys.path.insert(0, str(BASE / "scripts"))
try:
    import continuity_mirror as mirror
    from continuity_contract import digest
finally:
    del sys.path[0]


class Monitor:
    def __init__(self, disks: list[dict]) -> None:
        self.disks = disks
        self.jobs: dict = {}
        self.pivots: list[str] = []
        self.bad = ""
        self.error = False

    def call(self, cmd: str, **args: object) -> object:
        if cmd == "query-status":
            return {"running": True, "status": "running"}
        if cmd == "query-uuid":
            return {"UUID": uid(91)}
        if cmd == "query-block":
            return [{"device": d["device"], "inserted": {"drv": "raw", "ro": False,
                     "file": d["target" if d["device"] in self.pivots else "source"],
                     "image": {"virtual-size": d["bytes"], "format": "raw"}}} for d in self.disks]
        if cmd == "query-block-jobs":
            return [{"device": job, "status": "ready", "ready": True, "type": "mirror", "paused": False,
                     "io-status": "failed" if self.error else "ok"} for job in self.jobs]
        if cmd == "drive-mirror":
            self.jobs[args["job-id"]] = args["device"]
            return {}
        if cmd == "block-job-complete":
            dev = self.jobs.pop(args["device"])
            self.pivots.append(dev)
            if self.bad == dev:
                raise TimeoutError("ambiguous answer")
            return {}
        raise AssertionError(cmd)


@unittest.skipUnless(sys.platform == "linux", "Linux QMP driver")
class Mirror(Job):
    def setUp(self) -> None:
        super().setUp()
        rows = []
        for dev in ("data", "logs"):
            src = self.root / dev
            src.write_bytes(os.urandom(65536))
            rows.append({"device": dev, "source": str(src), "target": str(self.root / (dev + ".new")),
                         "dev": src.stat().st_dev, "ino": src.stat().st_ino, "bytes": 65536})
        self.mapping = self.root / "boot.json"
        self.mapping.write_text(json.dumps({"vm_uid": uid(91), "generation": 1, "state": "ready",
                                            "devices": {row["device"]: row["source"] for row in rows}}))
        self.plan.update(mode="mirror", vm_uid=uid(91), pid=123, disks=rows, qmp=str(self.root / "monitor.sock"),
                         speed_mib=32, mapping=str(self.mapping), mapping_sha256=digest(self.mapping.read_bytes()))
        self.monitor = Monitor(rows)
        self.enterContext(patch.object(mirror, "open_monitor", return_value=nullcontext(self.monitor)))
        self.enterContext(patch.object(mirror, "verify_open"))

    def test_wrong_guest_stale_source_or_occupied_target_cannot_begin(self) -> None:
        with patch.dict(self.plan, {"vm_uid": uid(92)}):
            self.assertEqual(self.run_job(check=True), 1)
        with patch.dict(self.plan["disks"][0], {"ino": 0}):
            self.assertEqual(self.run_job(check=True), 1)
        target = Path(self.plan["disks"][0]["target"])
        target.write_bytes(b"preserve")
        self.assertEqual(self.run_job(), 1)
        self.assertEqual(target.read_bytes(), b"preserve")
        self.assertEqual(json.loads(self.mapping.read_bytes())["state"], "ready")
        self.assertFalse(self.monitor.jobs)

    def test_selected_mode_cannot_apply_a_different_approval(self) -> None:
        path = self.root / "request.json"
        path.write_text(json.dumps(self.plan))
        with redirect_stderr(io.StringIO()):
            rc = cli.main(["run", "--manifest", str(path), "--manifest-sha256", digest(path.read_bytes()),
                           "--confirm", self.plan["batch_id"], "--expect-mode", "cycle"])
        self.assertEqual(rc, 1)
        self.assertFalse(self.job.exists())

    def test_synchronization_error_never_pivots(self) -> None:
        self.monitor.error = True
        self.assertEqual(self.run_job(), 1)
        self.assertEqual(len(self.monitor.jobs), 2)
        self.assertFalse(self.monitor.pivots)
        self.assertEqual(json.loads(self.mapping.read_bytes())["state"], "blocked")

    def test_ambiguous_first_pivot_blocks_reboot_and_never_replays(self) -> None:
        self.monitor.bad = "data"
        self.assertEqual(self.run_job(), 1)
        self.assertEqual(self.monitor.pivots, ["data"])
        self.assertEqual(json.loads(self.mapping.read_bytes())["state"], "blocked")
        self.assertFalse((self.job / "result.json").exists())
        self.assertEqual(self.run_job(), 1)
        self.assertEqual(self.monitor.pivots, ["data"])
