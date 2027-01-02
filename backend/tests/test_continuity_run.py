"""Run the recovery entry point against real archived files and an isolated hypervisor double."""
from __future__ import annotations

import base64
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import UUID
from xml.etree import ElementTree as ET

BASE = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(BASE / "scripts"), str(BASE / "backend")]
try:
    import continuity_run as cli
    import continuity_libvirt as hypervisor
    from src.services.kubernetes_cold_media import archive
finally:
    del sys.path[:2]


def uid(number: int) -> str:
    return str(UUID(int=number))


def stamp(minutes: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")


class Job(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.job = self.root / uid(1)
        self.plan = {"batch_id": uid(1), "cluster_id": uid(2), "cluster_revision": 3, "output": str(self.job),
                     "approved_at": stamp(-2), "expires_at": stamp(10), "timeout_seconds": 90}

    def run_job(self, check: bool = False, confirm: str = uid(1), invalid_pin: bool = False) -> int:
        path = self.root / "approved.json"
        path.write_text(json.dumps(self.plan), encoding="utf8")
        pin = "0" * 64 if invalid_pin else sha256(path.read_bytes()).hexdigest()
        args = ["check" if check else "run", "--manifest", str(path), "--manifest-sha256", pin]
        if not check:
            args.extend(["--confirm", confirm])
        self.stdout, self.stderr = io.StringIO(), io.StringIO()
        with redirect_stderr(self.stderr), redirect_stdout(self.stdout):
            return cli.main(args)

    def events(self) -> list[dict]:
        return [json.loads(row) for row in (self.job / "events.jsonl").read_text().splitlines()]


class Hypervisor:
    def __init__(self) -> None:
        self.network = ""
        self.domains: dict[str, ET.Element] = {}
        self.answer = ""
        self.collision = ""
        self.forward = False
        self.wrong_uid = False
        self.stale = False
        self.unhealthy = False

    def virsh(self, *args: str) -> str:
        if args[0] in ("net-list", "list"):
            return self.collision
        if args[0] == "net-create":
            self.network = Path(args[1]).read_text()
            return ""
        if args[0] == "net-dumpxml":
            return self.network.replace("</network>", '<forward mode="nat"/></network>') if self.forward else self.network
        if args[0] == "create":
            domain = ET.parse(args[1]).getroot()
            self.domains[domain.findtext("name", "")] = domain
            return ""
        if args[0] == "domstate":
            return "running"
        if args[0] == "qemu-agent-command":
            return self.agent(args[1], json.loads(args[2]))
        raise AssertionError(args)

    def agent(self, machine: str, request: dict) -> str:
        if request["execute"] == "guest-exec":
            args = request["arguments"]
            if args["path"] == "/usr/bin/cat" and args["arg"] == ["/proc/sys/kernel/random/boot_id"]:
                self.answer = uid(11 if machine.endswith("-cp") else 12)
                return '{"return":{"pid":41}}'
            if args["path"] == "/usr/bin/etcdctl" and "--cluster" in args["arg"]:
                self.answer = json.dumps([{"endpoint": "https://cp:2379", "health": not self.unhealthy}])
                return '{"return":{"pid":41}}'
            if args["path"] != "/usr/bin/kubectl" or "get" not in args["arg"]:
                raise AssertionError(args)
            url = args["arg"][-1]
            replies = {
                "/readyz": "ok",
                "/api/v1/namespaces/kube-system": {"metadata": {"uid": uid(78 if self.wrong_uid else 9)}},
                "/api/v1/nodes": {"items": [{"metadata": {"name": node}, "status": {
                    "nodeInfo": {"bootID": uid(50 if self.stale else (11 if node == "cp" else 12))}, "conditions": [
                    {"type": "Ready", "status": "True"}]}} for node in ("cp", "worker")]},
                "/api/v1/namespaces/shop/persistentvolumeclaims/data": {"status": {"phase": "Bound"}},
                "/apis/apps/v1/namespaces/shop/deployments/web": {"metadata": {"generation": 2},
                    "spec": {"replicas": 1}, "status": {"observedGeneration": 2, "availableReplicas": 1,
                                                      "readyReplicas": 1, "updatedReplicas": 1}},
            }
            value = replies[url]
            self.answer = value if isinstance(value, str) else json.dumps(value)
            return '{"return":{"pid":41}}'
        if request != {"execute": "guest-exec-status", "arguments": {"pid": 41}}:
            raise AssertionError(request)
        return json.dumps({"return": {"exited": True, "exitcode": 0,
                                      "out-data": base64.b64encode(self.answer.encode()).decode()}})


@unittest.skipUnless(sys.platform == "linux", "Linux exclusive publication and disk ownership")
class Cluster(Job):
    def setUp(self) -> None:
        super().setUp()
        source = self.root / "original"
        source.mkdir()
        media = []
        for key in ("system", "root", "orders"):
            content = key.encode().ljust(4096, b"\0")
            (source / f"{key}.img").write_bytes(content)
            media.append({"id": key, "size": len(content), "sha256": sha256(content).hexdigest()})
        inv = {"schema": 1, "cluster_id": uid(2), "cluster_revision": 3, "bundle_id": uid(3),
               "state": "offline", "volumes": ["orders"], "media": media, "nodes": [
                   {"id": "cp", "disks": ["system"], "control_plane": True, "etcd": True},
                   {"id": "worker", "disks": ["root"], "control_plane": False, "etcd": False}]}
        path = self.root / "inventory.json"
        path.write_text(json.dumps(inv))
        pin = sha256(path.read_bytes()).hexdigest()
        self.archive = self.root / "archive"
        archive(source, path, pin, self.archive)
        self.plan.update(mode="cluster", archive=str(self.archive), inventory_sha256=pin, cluster_uid=uid(9),
                         machines={"cp": {"mac": "52:54:00:00:00:01", "memory_mib": 4096, "cpus": 2, "extra": []},
                                   "worker": {"mac": "52:54:00:00:00:02", "memory_mib": 4096,
                                              "cpus": 2, "extra": ["orders"]}},
                         workloads={"shop/web": 1}, claims=["shop/data"])
        self.host = Hypervisor()
        self.enterContext(patch.object(hypervisor, "virsh", self.host.virsh))

    def test_check_then_start_all_machines_and_probe_api(self) -> None:
        self.assertEqual(self.run_job(check=True), 0, self.stderr.getvalue())
        self.assertFalse(self.job.exists())
        self.assertFalse(self.host.network or self.host.domains)
        self.assertEqual(self.run_job(), 0, self.stderr.getvalue())
        self.assertEqual(len(self.host.domains), 2)
        network = ET.fromstring(self.host.network)
        self.assertIsNone(network.find("forward"))
        self.assertIsNone(network.find("ip"))
        files = []
        for vm in self.host.domains.values():
            nic, = vm.findall("./devices/interface")
            self.assertEqual(nic.find("source").get("network"), network.findtext("name"))
            for disk in vm.findall("./devices/disk"):
                self.assertEqual(disk.find("driver").get("type"), "raw")
                path = Path(disk.find("source").get("file"))
                self.assertTrue(path.is_relative_to(self.job))
                self.assertEqual(path.read_bytes(), (self.archive / "media" / path.name).read_bytes())
                files.append(path.stem)
        self.assertCountEqual(files, ["system", "root", "orders"])
        report = json.loads((self.job / "result.json").read_bytes())
        self.assertEqual(report["status"], "isolated_ready")
        self.assertEqual(report["nodes_ready"], 2)
        self.assertEqual(self.run_job(), 1)
        self.assertEqual(len(self.host.domains), 2)

    def test_bad_approval_and_missing_disk_mapping_rejected_without_boot(self) -> None:
        self.assertEqual(self.run_job(confirm=uid(4)), 1)
        self.assertEqual(self.run_job(invalid_pin=True), 1)
        self.plan["machines"]["worker"]["extra"] = []
        self.assertEqual(self.run_job(check=True), 1)
        self.plan["machines"]["worker"]["extra"] = ["orders"]
        for key, value in (("expires_at", stamp(-1)), ("cluster_revision", 4), ("timeout_seconds", True)):
            with patch.dict(self.plan, {key: value}):
                self.assertEqual(self.run_job(check=True), 1)
        self.assertFalse(self.job.exists() or self.host.network or self.host.domains)

    def test_occupied_domain_or_corrupt_media_rejected_before_restore(self) -> None:
        self.host.collision = "dr-" + UUID(uid(1)).hex + "-cp"
        self.assertEqual(self.run_job(check=True), 1)
        self.host.collision = ""
        (self.archive / "media" / "system.img").write_bytes(b"0" * 4096)
        self.assertEqual(self.run_job(), 1)
        self.assertFalse(self.host.network or self.host.domains)
        self.assertEqual(self.events()[-1]["phase"], "failed")
        self.assertFalse((self.job / "result.json").exists())

    def test_network_with_forwarding_must_not_start_guests(self) -> None:
        self.host.forward = True
        self.assertEqual(self.run_job(), 1)
        self.assertTrue(self.host.network)
        self.assertFalse(self.host.domains)
        self.assertEqual(self.events()[-1]["phase"], "failed")

    def test_guest_cluster_mismatch_never_reports_ready(self) -> None:
        self.host.wrong_uid = True
        self.assertEqual(self.run_job(), 1)
        self.assertEqual(len(self.host.domains), 2)
        self.assertFalse((self.job / "result.json").exists())
        self.assertEqual(self.events()[-1]["phase"], "failed")

    def test_archived_ready_status_and_unhealthy_etcd_are_insufficient(self) -> None:
        inv = hypervisor.load_inventory(self.plan)
        self.host.network = "<network><name>" + hypervisor.prefix(self.plan) + "</name></network>"
        for flag in ("stale", "unhealthy"):
            with patch.object(self.host, flag, True):
                self.assertFalse(hypervisor.probe(self.plan, inv, float("inf")))
