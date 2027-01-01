"""Linux file-volume drills; no network, Kubernetes credentials, or real application data."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import UUID

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))
try:
    import continuity_volume as cli
    import continuity_volume_media as media
finally:
    sys.path.remove(str(SCRIPTS))


def uid(i: int) -> str:
    return str(UUID(int=i))


def identity(i: int) -> dict[str, str]:
    return {"cluster_uid": uid(i), "namespace": "demo", "namespace_uid": uid(i + 1), "pvc": "data",
            "pvc_uid": uid(i + 2), "pv": "pvc-" + uid(i + 2), "pv_uid": uid(i + 3),
            "volume_id_sha256": sha256(uid(i + 4).encode()).hexdigest()}


def stamp(minutes: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")


def approved() -> dict:
    return {"format": "offline-files-v1", "batch_id": uid(1), "source": identity(10), "target": identity(20),
            "approved_at": stamp(-5), "expires_at": stamp(10),
            "inventory": {"files": 1, "directories": 0, "bytes": 12, "content_sha256": "f" * 64}}


class Policy(unittest.TestCase):
    def test_plan_pins_two_independent_volumes_and_batch(self) -> None:
        base = approved()
        cli.validate(base)
        for key in ("cluster_uid", "namespace_uid", "pvc_uid", "pv_uid", "volume_id_sha256"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                cli.validate({**base, "target": {**base["target"], key: base["source"][key]}})
        for change in ({"expires_at": stamp(-2)}, {"approved_at": stamp(3)}, {"batch_id": uid(10)},
                       {"extra": True}, {"target": {**identity(20), "namespace": "kube-system"}},
                       {"inventory": {**base["inventory"], "files": True}}):
            with self.assertRaises(ValueError):
                cli.validate({**base, **change})

    def test_only_pinned_fresh_observation_for_this_pod(self) -> None:
        plan = approved()
        facts = {"batch_id": plan["batch_id"], "identity": plan["target"], "pod_uid": uid(30),
                 "observed_at": stamp(-1), "mount": "/volume", "writers": 0, "read_only": False}
        with patch.dict(os.environ, {"POD_UID": uid(30)}):
            cli.check_observation(plan, facts, "target", Path("/volume"), False)
            for change in ({"identity": plan["source"]}, {"pod_uid": uid(31)}, {"writers": 1}, {"writers": False},
                           {"batch_id": uid(77)}, {"observed_at": stamp(-30)}, {"mount": "/wrong"}, {"read_only": 0}):
                with self.assertRaises(ValueError):
                    cli.check_observation(plan, {**facts, **change}, "target", Path("/volume"), False)

    def test_no_mount_or_nested_mount(self) -> None:
        with self.assertRaises(ValueError):
            cli.check_mount(Path("/"), False)
        for text in ("1 0 0:1 / /volume rw - ext4 dev rw",
                     "1 0 0:1 / /volume ro - ext4 dev rw\n2 1 0:2 / /volume/sneak ro - ext4 dev ro"):
            with self.assertRaises(ValueError):
                cli.check_mounts("/volume", True, text)
        cli.check_mounts("/volume", True, "1 0 0:1 / /volume ro - ext4 dev rw")


@unittest.skipUnless(sys.platform == "linux", "Linux file descriptors and no-replace publication")
class Transfer(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.src = self.root / "src"
        self.dst = self.root / "dst"
        self.dst.mkdir()
        self.payload = self.src / "data"
        (self.payload / "nested" / "empty").mkdir(parents=True)
        (self.payload / "nested" / "payload").write_bytes(bytes(range(256)) * 4097)
        (self.payload / "empty").touch()
        self.archive = self.root / "sample.bin"
        self.plan = {**approved(), "inventory": media.inventory(self.payload)}
        self.pin = sha256(json.dumps(self.plan).encode()).hexdigest()

    def export(self) -> str:
        return media.export_file(self.src, self.archive, self.pin, self.plan["inventory"])

    def restore(self, expected: str, pin: str = "") -> None:
        media.import_file(self.dst, self.archive, expected, pin or self.pin, self.plan["inventory"])

    def test_binary_empty_file_empty_folder_and_no_overwrite(self) -> None:
        sha = self.export()
        self.assertEqual(sha256(self.archive.read_bytes()).hexdigest(), sha)
        self.restore(sha)
        self.assertEqual(media.inventory(self.dst / "data"), self.plan["inventory"])
        self.assertTrue((self.dst / "data/nested/empty").is_dir())
        with self.assertRaises((ValueError, OSError)):
            self.restore(sha)
        with self.assertRaises((ValueError, OSError)):
            self.export()
        self.assertEqual(sha256(self.archive.read_bytes()).hexdigest(), sha)

    def test_reject_wrong_digest_batch_corruption_and_unsafe_path(self) -> None:
        sha = self.export()
        for bad, pin in (("a" * 64, self.pin), (sha, "b" * 64)):
            with self.assertRaises(ValueError):
                self.restore(bad, pin)
        raw = self.archive.read_bytes()
        for bad_bytes in (raw[:-1], raw + b"trailer", raw.replace(b"payload", b"../evil"),
                          raw.replace(b"nested", b"/other"), raw.replace(b"payload", b"invalid"),
                          raw.replace(b"nested", b"bad\\xx")):
            self.assertNotEqual(raw, bad_bytes)
            self.archive.write_bytes(bad_bytes)
            with self.assertRaises((ValueError, OSError)):
                self.restore(sha256(bad_bytes).hexdigest())
            self.assertFalse(list(self.dst.iterdir()))
            self.assertFalse((self.root / "evil").exists())

    def test_reject_nonempty_and_linked_target_or_media(self) -> None:
        sha = self.export()
        (self.dst / ".existing").write_bytes(b"preserve me")
        with self.assertRaises(ValueError):
            self.restore(sha)
        self.assertEqual((self.dst / ".existing").read_bytes(), b"preserve me")
        self.dst = self.root / "alias"
        self.dst.symlink_to(self.root / "dst")
        with self.assertRaises((ValueError, OSError)):
            self.restore(sha)
        self.dst = self.root / "clean"
        self.dst.mkdir()
        self.archive = self.root / "linked"
        self.archive.symlink_to(self.root / "sample.bin")
        with self.assertRaises((ValueError, OSError)):
            self.restore(sha)

    def test_reject_changed_source_and_special_files(self) -> None:
        payload = self.payload / "nested/payload"
        payload.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.export()
        self.assertFalse(self.archive.exists())
        for make in (lambda path: path.symlink_to(payload), lambda path: os.link(payload, path), os.mkfifo):
            other = self.payload / "unexpected"
            make(other)
            with self.assertRaises((OSError, ValueError)):
                media.inventory(self.payload)
            other.unlink()

    def test_publication_race_preserves_competing_directory(self) -> None:
        sha = self.export()
        original = media.publish

        def race(staged: Path, final: Path) -> None:
            final.mkdir()
            original(staged, final)

        with patch.object(media, "publish", race), self.assertRaises((ValueError, OSError)):
            self.restore(sha)
        self.assertFalse(list((self.dst / "data").iterdir()))


if __name__ == "__main__":
    unittest.main()
