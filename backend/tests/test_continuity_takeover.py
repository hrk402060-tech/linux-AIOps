"""Real local service endpoints, write fencing and routing; restored libvirt API double."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler
import json
from pathlib import Path
import socketserver
import sys
from threading import Thread
import unittest
from unittest.mock import patch

import test_continuity_run as cold

sys.path.insert(0, str(cold.BASE / "scripts"))
try:
    import continuity_gate as gate
    import continuity_takeover as takeover
    from continuity_contract import digest
finally:
    del sys.path[0]


class Health(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        assert self.path == "/continuity/v1/ready"
        endpoint = self.server.endpoint
        endpoint["requests"] += 1
        status = endpoint["status"]
        if endpoint.get("recover_after") == endpoint["requests"]:
            endpoint["status"] = 200
        body = json.dumps(endpoint["body"]).encode()
        self.send_response_only(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@unittest.skipUnless(sys.platform == "linux", "Linux local authority and guest inventory")
class Takeover(cold.Job):
    def setUp(self) -> None:
        cluster = cold.Cluster()
        self.addCleanup(cluster.doCleanups)
        cluster.setUp()
        self.assertEqual(cluster.run_job(), 0, cluster.stderr.getvalue())
        self.root, self.job, self.plan, self.host = cluster.root, cluster.job, cluster.plan, cluster.host
        recovery = self.root / "approved.json"
        recovery.rename(self.root / "restore.json")
        recovery = self.root / "restore.json"
        report = self.job / "result.json"

        def virsh(*args: str) -> str:
            if args[0] == "domuuid":
                return self.host.domains[args[1]].findtext("uuid")
            return self.host.virsh(*args)

        self.enterContext(patch.object(cold.hypervisor, "virsh", virsh))
        self.gateway = self.root / "gateway"
        self.old, self.new = cold.uid(41), cold.uid(42)
        self.job = self.root / cold.uid(5)
        self.plan = {k: self.plan[k] for k in ("cluster_id", "cluster_revision", "approved_at", "expires_at")}
        self.plan.update(mode="takeover", output=str(self.job), batch_id=cold.uid(5), timeout_seconds=6,
                         recovery=str(recovery), recovery_sha256=digest(recovery.read_bytes()),
                         receipt_sha256=digest(report.read_bytes()), source_id=self.old, target_id=self.new,
                         gateway=str(self.gateway), generation=1, checkpoint=0, failures=2, interval_seconds=1,
                         marker_sha256=digest(b"restored-marker"))
        gate.initialize(self.gateway, self.old)
        self.primary = self.endpoint(self.old, 503)
        self.standby = self.endpoint(self.new, 200)

    def endpoint(self, site: str, status: int) -> dict:
        endpoint = {"status": status, "requests": 0, "body": {"site": site, "cluster_uid": cold.uid(9),
                    "recovery_batch": cold.uid(1) if site == self.new else None, "checkpoint": 0,
                    "marker_sha256": self.plan["marker_sha256"]}}
        server = socketserver.UnixStreamServer(str(self.gateway / (site + ".sock")), Health)
        server.endpoint = endpoint
        thread = Thread(target=server.serve_forever, args=(.01,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return endpoint

    def switch(self, check: bool = False) -> int:
        return self.run_job(check=check, confirm=cold.uid(5))

    def test_health_observation_fence_and_real_entry_switch(self) -> None:
        takeover.validate(self.plan)
        self.assertEqual(self.switch(True), 0, self.stderr.getvalue())
        self.assertFalse(self.job.exists())
        self.assertEqual(gate.owner(self.gateway)["site"], self.old)
        self.assertEqual(self.switch(), 0, self.stderr.getvalue())
        self.assertGreaterEqual(self.primary["requests"], 3)
        self.assertGreaterEqual(self.standby["requests"], 3)
        self.assertEqual(gate.health(self.gateway / "active.sock")[1]["site"], self.new)
        result = json.loads((self.job / "result.json").read_bytes())
        self.assertEqual(result["status"], "takeover_ready")
        self.assertEqual(result["generation"], 2)
        with self.assertRaises(ValueError), gate.writer(self.gateway, self.old, 1):
            self.fail("old writer entered")
        with gate.writer(self.gateway, self.new, 2) as checkpoint:
            self.assertEqual(checkpoint, 1)
        self.assertEqual(self.switch(), 1)

    def test_recovered_primary_must_not_switch(self) -> None:
        self.primary["recover_after"] = 2
        self.assertEqual(self.switch(), 1)
        self.assertEqual(gate.owner(self.gateway)["site"], self.old)
        self.assertFalse((self.job / "result.json").exists())

    def test_latest_writer_invalidates_plan_while_probing(self) -> None:
        health = gate.health

        def during_probe(path: Path) -> tuple[int, dict]:
            result = health(path)
            if self.primary["requests"] == 2 and path.name == self.old + ".sock":
                with gate.writer(self.gateway, self.old, 1):
                    self.primary["body"]["checkpoint"] = 1
            return result

        with patch.object(gate, "health", during_probe):
            self.assertEqual(self.switch(), 1)
        self.assertEqual(gate.grant(self.gateway, self.old, 1)["checkpoint"], 1)
        self.assertFalse((self.job / "result.json").exists())

    def test_approval_drift_old_checkpoint_and_unhealthy_target_do_not_fence(self) -> None:
        for field in ("receipt_sha256", "recovery_sha256"):
            with patch.dict(self.plan, {field: "0" * 64}):
                self.assertEqual(self.switch(True), 1)
        with patch.dict(self.standby["body"], {"marker_sha256": "0" * 64}):
            self.assertEqual(self.switch(True), 1)
        with patch.dict(self.standby, {"status": 503}):
            self.assertEqual(self.switch(True), 1)
        with patch.object(self.host, "unhealthy", True):
            self.assertEqual(self.switch(True), 1)
        with patch.object(self.host, "wrong_uid", True):
            self.assertEqual(self.switch(True), 1)
        with gate.writer(self.gateway, self.old, 1):
            with self.assertRaises(BlockingIOError), gate.exclusive(self.gateway):
                self.fail("overlapping authority")
        self.assertEqual(self.switch(True), 1)
        self.assertEqual(gate.owner(self.gateway)["site"], self.old)

    def test_route_error_leaves_both_endpoints_write_fenced(self) -> None:
        with patch.object(gate, "route", side_effect=OSError("private fixture")):
            self.assertEqual(self.switch(), 1)
        self.assertEqual(gate.owner(self.gateway)["site"], self.new)
        self.assertNotIn("private fixture", self.stderr.getvalue())
        self.assertFalse((self.job / "result.json").exists())
        for site, generation in ((self.old, 1), (self.new, 2)):
            with self.assertRaises(ValueError), gate.writer(self.gateway, site, generation):
                self.fail("writer admitted during incomplete handover")

    def test_unconfirmed_entry_keeps_old_site_fenced(self) -> None:
        original = gate.route

        def switch(directory: Path, site: str) -> None:
            original(directory, site)
            self.standby["status"] = 503

        with patch.object(gate, "route", switch):
            self.assertEqual(self.switch(), 1)
        self.assertEqual(gate.owner(self.gateway)["site"], self.new)
        self.assertFalse((self.job / "result.json").exists())
        self.assertEqual(self.events()[-1]["phase"], "failed")
        self.assertIn("entry_switched", [event["phase"] for event in self.events()])
