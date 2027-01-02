"""Real Linux files, controlled Kubernetes API responses, no access to any cluster."""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from test_continuity_run import BASE, Job, uid

sys.path.insert(0, str(BASE / "scripts"))
try:
    import continuity_delta as delta
    import continuity_live as live
    import continuity_kube as kube
    from continuity_contract import digest, encode
finally:
    del sys.path[0]


def template() -> dict:
    volumes = [{"name": key, "persistentVolumeClaim": {"claimName": key}} for key in ("orders", "files")]
    mounts = [{"name": key, "mountPath": "/" + key} for key in ("orders", "files")]
    return {"spec": {"volumes": volumes, "containers": [{"name": "web", "volumeMounts": mounts}]}}


class Api:
    def __init__(self, configs: dict) -> None:
        self.configs = configs
        self.replicas = {"source": 1, "target": 0}
        self.writes: list[tuple[str, int]] = []
        self.extra_writer = False
        self.wrong_pv = False
        self.activation_failure = False

    def request(self, side: dict, url: str, body: list | None = None) -> dict:
        role = side["namespace"]
        meta = {"uid": side["deployment_uid"], "generation": 3, "resourceVersion": "41"}
        if body is not None:
            self.scale(role, meta, body)
        replicas = self.replicas[role]
        if url == "/api/v1/namespaces/kube-system":
            return {"metadata": {"uid": side["cluster_uid"]}}
        if url == f"/api/v1/namespaces/{role}":
            return {"metadata": {"uid": side["namespace_uid"]}}
        if url.endswith("/deployments/web"):
            return {"metadata": meta, "spec": {"replicas": replicas, "template": template()},
                    "status": {"observedGeneration": 3, "readyReplicas": replicas,
                               "updatedReplicas": replicas, "replicas": replicas, "availableReplicas": replicas}}
        if url.endswith("/horizontalpodautoscalers"):
            return {"items": []}
        if url.endswith("/pods"):
            pod = {"metadata": {"ownerReferences": [owner("ReplicaSet", uid(101))]},
                   "spec": template()["spec"], "status": {"phase": "Running", "conditions": [
                       {"type": "Ready", "status": "True"}]}}
            return {"items": [pod] if replicas or self.extra_writer else []}
        if url.endswith("/replicasets/rs"):
            return {"metadata": {"uid": uid(101), "ownerReferences": [owner("Deployment", meta["uid"], "web")]}}
        for vol in self.configs[role]["volumes"]:
            if url.endswith("/persistentvolumeclaims/" + vol["pvc"]):
                return {"metadata": {"uid": vol["pvc_uid"]}, "status": {"phase": "Bound"},
                        "spec": {"volumeName": vol["pv"], "volumeMode": "Filesystem",
                                 "accessModes": ["ReadWriteMany"]}}
            if url.endswith("/persistentvolumes/" + vol["pv"]):
                return {"metadata": {"uid": vol["pv_uid"]}, "status": {"phase": "Bound"},
                        "spec": {"claimRef": {"namespace": role, "name": vol["pvc"], "uid": vol["pvc_uid"]},
                                 "volumeMode": "Filesystem", "csi": {"driver": "test.csi",
                                 "volumeHandle": "other" if self.wrong_pv else vol["pv"]}}}
        raise AssertionError(url)

    def scale(self, role: str, meta: dict, body: list) -> None:
        expected = [{"op": "test", "path": "/metadata/uid", "value": meta["uid"]},
                    {"op": "test", "path": "/metadata/resourceVersion", "value": "41"},
                    {"op": "test", "path": "/spec/replicas", "value": self.replicas[role]},
                    {"op": "replace", "path": "/spec/replicas", "value": 1 - self.replicas[role]}]
        if body != expected:
            raise AssertionError(body)
        self.replicas[role] = body[-1]["value"]
        self.writes.append((role, self.replicas[role]))
        if role == "source":
            first, second = (Path(v["mount"]) / "data" for v in self.configs[role]["volumes"])
            (first / "old").unlink()
            (first / "新增").write_bytes(b"delta")
            (second / "binary").write_bytes(b"same-length")
        elif self.activation_failure:
            raise TimeoutError("credential-not-for-logs")


def owner(kind: str, identity: str, name: str = "rs") -> dict:
    return {"kind": kind, "uid": identity, "name": name, "controller": True}


@unittest.skipUnless(sys.platform == "linux", "Linux locks and exclusive publication")
class Migration(Job):
    def setUp(self) -> None:
        super().setUp()
        self.plan.update(mode="volumes", source=self.side("source", 10), target=self.side("target", 20))
        self.source, self.target = self.plan["source"]["volumes"], self.plan["target"]["volumes"]
        self.api = Api(self.plan)
        self.enterContext(patch.object(kube, "request", self.api.request))
        self.enterContext(patch.object(live, "mount_identity", lambda root, ro: digest(str(root).encode())))

    def side(self, role: str, n: int) -> dict:
        volumes = []
        for i, pvc in enumerate(("orders", "files")):
            path = self.root / (role + "-" + pvc)
            path.mkdir()
            if role == "source":
                (path / "data/empty").mkdir(parents=True)
                (path / "data/old").write_bytes(b"old")
                (path / "data/binary").write_bytes(b"new-content")
                (path / "data/large").write_bytes(bytes(range(256)) * 4097)
            pv = role + "-" + pvc
            volumes.append({"pvc": pvc, "pv": pv, "pvc_uid": uid(n + 3 + i), "pv_uid": uid(n + 5 + i),
                            "mount": str(path), "mount_sha256": digest(str(path).encode()),
                            "volume_id_sha256": sha256(("test.csi\n" + pv).encode()).hexdigest()})
        return {"server": "https://" + role + ".invalid:6443", "ca": "/certs/" + role, "ca_sha256": "f" * 64,
                "token_file": "/tokens/" + role, "cluster_uid": uid(n), "namespace": role,
                "namespace_uid": uid(n + 1), "deployment": "web", "deployment_uid": uid(n + 2),
                "template_sha256": digest(encode(template())), "volumes": volumes}

    def test_online_delta_add_modify_delete_and_activate_one_writer(self) -> None:
        self.assertEqual(self.run_job(check=True), 0, self.stderr.getvalue())
        self.assertFalse(self.api.writes or self.job.exists())
        self.assertEqual(self.run_job(), 0, self.stderr.getvalue())
        self.assertEqual(self.api.writes, [("source", 0), ("target", 1)])
        report = json.loads((self.job / "result.json").read_bytes())
        self.assertEqual(report["status"], "target_ready")
        self.assertEqual(len(report["volumes"]), 2)
        self.assertEqual(sum(vol["delta_bytes"] for vol in report["volumes"]), 16)
        for src, dst in zip(self.source, self.target, strict=True):
            left, right = Path(src["mount"]), Path(dst["mount"])
            self.assertEqual(os.listdir(right), ["data"])
            self.assertEqual(sorted(p.relative_to(left) for p in left.rglob("*")),
                             sorted(p.relative_to(right) for p in right.rglob("*")))
            for path in left.rglob("*"):
                if path.is_file():
                    self.assertEqual(path.read_bytes(), (right / path.relative_to(left)).read_bytes())

    def test_storage_alias_wrong_pv_wrong_mount_and_additional_writer_rejected(self) -> None:
        for key in ("pv_uid", "pvc_uid", "mount", "volume_id_sha256", "mount_sha256"):
            with patch.dict(self.target[0], {key: self.source[1][key]}):
                self.assertEqual(self.run_job(check=True), 1)
        for key in ("cluster_uid", "namespace_uid", "deployment_uid"):
            with patch.dict(self.plan["target"], {key: self.plan["source"][key]}):
                self.assertEqual(self.run_job(check=True), 1)
        with patch.object(self.api, "wrong_pv", True):
            self.assertEqual(self.run_job(check=True), 1)
        self.api.extra_writer = True
        self.assertEqual(self.run_job(check=True), 1)
        self.assertFalse(self.api.writes)

    def test_nonempty_destination_and_symlink_rejected_before_stopping(self) -> None:
        file = Path(self.target[1]["mount"]) / ".private"
        file.write_bytes(b"preserved")
        self.assertEqual(self.run_job(check=True), 1)
        self.assertEqual(file.read_bytes(), b"preserved")
        file.unlink()
        (Path(self.source[0]["mount"]) / "data/link").symlink_to(self.root / "approved.json")
        self.assertEqual(self.run_job(), 1)
        self.assertFalse(self.api.writes)

    def test_directories_alone_are_rejected_at_preflight(self) -> None:
        data = Path(self.source[0]["mount"]) / "data"
        for name in ("old", "binary", "large"):
            (data / name).unlink()
        self.assertEqual(self.run_job(check=True), 1)
        self.assertFalse(self.api.writes or self.job.exists())

    def test_source_modified_after_publication_aborts_activation(self) -> None:
        last = Path(self.target[1]["mount"]) / "data"
        original = delta.publish

        def drift(staged: Path, final: Path) -> None:
            original(staged, final)
            if final == last:
                (Path(self.source[0]["mount"]) / "data/late").write_bytes(b"unapproved")

        with patch.object(delta, "publish", drift):
            self.assertEqual(self.run_job(), 1)
        self.assertEqual(self.api.writes, [("source", 0)])
        self.assertEqual(self.events()[-2]["phase"], "verifying_group")
        self.assertFalse((self.job / "result.json").exists())

    def test_provider_error_content_is_never_returned(self) -> None:
        with patch.object(kube, "request", side_effect=ValueError("SensitiveValue")):
            self.assertEqual(self.run_job(), 1)
        self.assertNotIn("SensitiveValue", self.stderr.getvalue() + json.dumps(self.events()))

    def test_partial_publish_preserves_competing_file_and_stops_before_activation(self) -> None:
        destination = Path(self.target[1]["mount"]) / "data"
        original = delta.publish

        def competing(staged: Path, final: Path) -> None:
            if final == destination:
                destination.write_bytes(b"preserved")
            original(staged, final)

        with patch.object(delta, "publish", competing):
            self.assertEqual(self.run_job(), 1)
        self.assertEqual(destination.read_bytes(), b"preserved")
        self.assertEqual(self.api.writes, [("source", 0)])
        self.assertEqual(self.events()[-1]["phase"], "failed")
        self.assertFalse((self.job / "result.json").exists())

    def test_lost_activation_reply_never_replays_patch_or_restarts_source(self) -> None:
        self.api.activation_failure = True
        self.assertEqual(self.run_job(), 1)
        self.assertEqual(self.api.writes, [("source", 0), ("target", 1)])
        self.assertEqual(self.events()[-1]["phase"], "failed")
        self.assertEqual(self.events()[-2]["phase"], "activating_target")
        self.assertNotIn("credential", json.dumps(self.events()) + self.stderr.getvalue())
        self.assertFalse((self.job / "result.json").exists())
        self.assertEqual(self.run_job(), 1)
        self.assertEqual(len(self.api.writes), 2)


@unittest.skipUnless(sys.platform == "linux" and os.getenv("CONTINUITY_TEST_MOUNT"), "dedicated test tmpfs")
class LinuxMount(unittest.TestCase):
    def test_real_mount_must_match_flags_and_root(self) -> None:
        root = Path(os.environ["CONTINUITY_TEST_MOUNT"])
        self.assertEqual(len(live.mount_identity(root, False)), 64)
        with self.assertRaises(ValueError):
            live.mount_identity(root, True)
        with self.assertRaises(ValueError):
            live.mount_identity(Path("/"), False)
