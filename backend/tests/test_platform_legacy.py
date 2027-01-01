"""The historical mount-based site is an export source, never a managed volume."""
from contextlib import nullcontext
from copy import deepcopy
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import stat
import sys
from typing import BinaryIO
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import platform_maintenance as admin  # noqa: E402
import platform_legacy as legacy  # noqa: E402
import platform_legacy_archive as archive  # noqa: E402

PROJECT = "linux-vuln-sentinel"
IDS = {"backend": "a" * 64, "frontend": "b" * 64, "postgres": "c" * 64}


def mount(dest: str, src: Path) -> dict:
    return {"Type": "bind", "Source": str(src), "Destination": dest, "RW": False}


def vol(dest: str, name: str) -> dict:
    return {"Type": "volume", "Name": name, "Destination": dest, "RW": True}


def layout(home: Path) -> dict:
    mounts = {"frontend": [mount("/usr/share/nginx/html", home / "frontend/dist"),
                           mount("/etc/nginx/conf.d/default.conf", home / "frontend/nginx.conf")],
              "backend": [mount("/app/src", home / "backend/src"), mount("/app/migrations", home / "backend/migrations"),
                          mount("/opt/platform-runtime", home / "backend/runtime-deps-2c98e5b"),
                          vol("/var/lib/linux-ops", PROJECT + "_platform_storage")],
              "postgres": [vol("/var/lib/postgresql/data", PROJECT + "_postgres_data")]}
    return {role: {"id": cid, "image": "sha256:" + cid, "name": f"/{PROJECT}-{role}-1",
                   "project": PROJECT, "service": role, "healthy": "healthy", "privileged": False,
                   "mounts": mounts[role], "ports": {}, "networks": {PROJECT + "_sentinel_internal":
                                                                       {"NetworkID": "7" * 64}}}
            for role, cid in IDS.items()}


def test_match_readonly_old_mounts_and_reject_unrelated_instances(tmp_path: Path) -> None:
    info = layout(tmp_path)
    legacy.validate(tmp_path, PROJECT, IDS, info)
    for role, changes in [
        ("postgres", {"ports": {"5432/tcp": [{"HostPort": "5432"}]}}),
        ("postgres", {"mounts": [vol("/var/lib/postgresql/data", "opsfake_database")]}),
        ("backend", {"project": "other"}), ("backend", {"privileged": True}),
        ("backend", {"mounts": [*info["backend"]["mounts"], mount("/docker", Path("/var/run/docker.sock"))]}),
        ("frontend", {"mounts": [mount("/usr/share/nginx/html", tmp_path / "other")]}),
        ("postgres", {"networks": {"other": {"NetworkID": "1" * 64}}}),
        ("frontend", {"healthy": "unhealthy"}), ("postgres", {"id": "8" * 64}),
    ]:
        bad = deepcopy(info)
        bad[role].update(changes)
        with pytest.raises(ValueError):
            legacy.validate(tmp_path, PROJECT, IDS, bad)
    info["backend"]["mounts"][0]["RW"] = True
    with pytest.raises(ValueError):
        legacy.validate(tmp_path, PROJECT, IDS, info)


@pytest.mark.parametrize("old", ["15|20261231_61|84|12345", "16|old|84|12345", "16|20261231_61|83|12345",
                                 "16|20261231_61|84|321", "", "16|20261231_61|84|12345\nmalformed"])
def test_block_unsupported_database_or_different_live_backend(old: str, monkeypatch: pytest.MonkeyPatch) -> None:
    actual = "16|20261231_61|84|12345"
    monkeypatch.setattr(legacy.platform, "docker", Mock(side_effect=[old, actual]))
    with pytest.raises(ValueError):
        legacy.identity(IDS)


def test_status_is_read_only_and_confirmation_is_bound_to_site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(legacy.platform, "check_local", Mock())
    monkeypatch.setattr(legacy, "validate_home", Mock())
    monkeypatch.setattr(legacy.site, "locked", Mock(return_value=nullcontext()))
    monkeypatch.setattr(legacy, "discover", Mock(return_value=(IDS, "a" * 64)))
    backup = Mock(side_effect=AssertionError("unexpected export"))
    monkeypatch.setattr(archive, "backup", backup)
    status = admin.options(["legacy-status", "--home", str(tmp_path)])
    result = admin.maintain(status)
    assert result["project"] == PROJECT and result["confirmation"] == "a" * 64
    assert result["mode"] == "legacy" and result["operations"] == ["legacy-backup"]
    assert IDS["postgres"] not in json.dumps(result)
    args = admin.options(["legacy-backup", "--home", str(tmp_path), "--confirm", "b" * 64,
                          "--output", str(tmp_path.parent / "other")])
    with pytest.raises(ValueError, match="confirmation"):
        admin.maintain(args)
    backup.assert_not_called()
    assert not list(tmp_path.iterdir())


def test_reject_unconfirmed_and_unsafe_legacy_invocations(tmp_path: Path) -> None:
    for command in (["legacy-backup"], ["legacy-backup", "--confirm", "a" * 64],
                    ["legacy-status", "--project", "../unknown"], ["legacy-status", "--target", "other"]):
        with pytest.raises(SystemExit):
            admin.options([*command, "--home", str(tmp_path)])
    (tmp_path / "state.json").write_text("{}")
    with pytest.raises(ValueError):
        legacy.validate_home(tmp_path)


def test_untrusted_site_diagnoses_all_permissions_without_docker_or_backup(tmp_path: Path,
                                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    fixture = {".": (1000, 0o777), "backend/src": (0, 0o777), "backend/migrations": (0, 0o775)}
    for rel in ("backend/src", "backend/migrations", "frontend/dist"):
        (tmp_path / rel).mkdir(parents=True)
    (tmp_path / "frontend/dist/index.html").write_text("never expose this")
    real = Path.lstat

    def metadata(path: Path) -> os.stat_result:
        if not path.is_relative_to(tmp_path):
            return real(path)
        rel = path.relative_to(tmp_path).as_posix()
        file = rel.endswith(".html")
        uid, mode = fixture.get(rel, (0, 0o644 if file else 0o755))
        return os.stat_result(((stat.S_IFREG if file else stat.S_IFDIR) | mode, 0, 0, 1, uid, uid, 42, 0, 0, 0))

    blocked = Mock(side_effect=AssertionError("unsafe operation"))
    monkeypatch.setattr(Path, "lstat", metadata)
    monkeypatch.setattr(legacy.platform, "check_local", Mock())
    monkeypatch.setattr(legacy.platform, "docker", blocked)
    monkeypatch.setattr(legacy.platform, "digest", blocked)
    monkeypatch.setattr(legacy.site, "locked", blocked)
    monkeypatch.setattr(archive, "backup", blocked)
    report = admin.maintain(admin.options(["legacy-status", "--home", str(tmp_path)]))
    assert report["phase"] == "blocked" and report["trusted"] is False and report["operations"] == []
    assert not {"pg_major", "schema", "confirmation"} & set(report)
    assert {p["path"]: p["reasons"] for p in report["path_issues"]} == {
        ".": ["non_root_owner", "group_writable", "world_writable"],
        "backend/src": ["group_writable", "world_writable"], "backend/migrations": ["group_writable"]}
    assert str(tmp_path) not in str(report) and "never expose" not in str(report)
    with pytest.raises(ValueError, match="untrusted legacy path"):
        admin.maintain(admin.options(["legacy-backup", "--home", str(tmp_path), "--confirm", "a" * 64,
                                      "--output", str(tmp_path.parent / "other")]))
    blocked.assert_not_called()


def test_missing_and_wrong_paths_never_enter_legacy_containers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "backend").write_text("never expose this")
    monkeypatch.setattr(legacy, "discover", Mock(side_effect=AssertionError("unexpected Docker probe")))
    report = legacy.maintain(admin.options(["legacy-status", "--home", str(tmp_path)]))
    issues = {p["path"]: p["reasons"] for p in report["path_issues"]}
    assert "wrong_type" in issues["backend"] and "missing" in issues["frontend"]
    assert "never expose" not in str(report)


@pytest.mark.parametrize("mode,owner,expected", [
    (stat.S_IFREG | 0o664, 0, "group_writable"),
    (stat.S_IFREG | 0o644, 1000, "non_root_owner"),
    (stat.S_IFLNK | 0o777, 0, "symlink"),
    (stat.S_IFIFO | 0o600, 0, "wrong_type"),
    (stat.S_IFREG | 0o644, 0, None),
])
def test_nested_runtime_metadata_checked_before_entering_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: int, owner: int, expected: str | None,
) -> None:
    info = layout(tmp_path)
    for path in ("backend/runtime-deps-2c98e5b", "backend/src/services", "backend/migrations", "frontend/dist"):
        (tmp_path / path).mkdir(parents=True)
    inner = tmp_path / "backend/src/services/private-name.py"
    inner.write_text("private-content")
    (tmp_path / "frontend/dist/index.html").write_text("index")
    (tmp_path / "frontend/nginx.conf").write_text("config")
    original = Path.lstat

    def metadata(path: Path) -> os.stat_result:
        if not path.is_relative_to(tmp_path):
            return original(path)
        if path == inner:
            return os.stat_result((mode, 1, 0, 1, owner, 0, 15, 0, 0, 0))
        other = stat.S_IFDIR | 0o755 if path.is_dir() else stat.S_IFREG | 0o644
        return os.stat_result((other, 1, 0, 1, 0, 0, 15, 0, 0, 0))

    def inspect(*args: str) -> str:
        if args[0] == "inspect":
            return json.dumps(next(v for v in info.values() if v["id"] == args[-1]))
        assert args[0] == "volume"
        return json.dumps({"name": args[-1], "driver": "local", "options": {}, "project": PROJECT,
                           "key": args[-1].removeprefix(PROJECT + "_")})

    monkeypatch.setattr(Path, "lstat", metadata)
    monkeypatch.setattr(legacy.site, "containers", Mock(return_value=IDS))
    monkeypatch.setattr(legacy.platform, "docker", inspect)
    identity = Mock(return_value="16|20261231_61|84|1234")
    monkeypatch.setattr(legacy, "identity", identity)
    if expected is None:
        assert legacy.discover(tmp_path, PROJECT)[0] == IDS
        identity.assert_called_once()
    else:
        with pytest.raises(legacy.UnsafePaths) as exc:
            legacy.discover(tmp_path, PROJECT)
        identity.assert_not_called()
        assert exc.value.issues[0]["path"] == "backend/src"
        assert expected in exc.value.issues[0]["reasons"]
        assert "private-" not in str(exc.value.issues)


def test_export_uses_shared_snapshot_and_does_not_publish_on_drift(tmp_path: Path,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "site"
    home.mkdir()
    output = tmp_path / "point"
    token = "00000009-00000010-1"
    counts = "alembic_version|1\n" + "".join(f"table_{i}|2\n" for i in range(83))
    attempts = []

    def docker(*args: str, query: str | None = None, dest: BinaryIO | None = None, timeout: int) -> str:
        attempts.append(args)
        assert args[0] == "exec" and IDS["postgres"] in args
        if dest:
            assert "pg_dump" in args and "--snapshot" in args and token in args
            dest.write(b"PGDMP-test")
            return ""
        assert "snapshot=" + token in args and query and "SET TRANSACTION SNAPSHOT" in query
        return counts

    monkeypatch.setattr(archive, "exported", lambda cid: nullcontext(token))
    monkeypatch.setattr(archive, "docker", docker)
    monkeypatch.setattr(archive.site, "private", Mock())
    old = (IDS, "d" * 64)
    monkeypatch.setattr(legacy, "discover", Mock(return_value=(IDS, "e" * 64)))
    with pytest.raises(ValueError, match="changed"):
        archive.backup(home, PROJECT, old, output)
    assert not output.exists()
    monkeypatch.setattr(legacy, "discover", Mock(return_value=old))
    result = archive.backup(home, PROJECT, old, output)
    assert result["tables"] == 84 and result["rows"] == 167
    assert result["archive_sha256"] == hashlib.sha256((output / "management.dump").read_bytes()).hexdigest()
    assert result["manifest_sha256"] == hashlib.sha256((output / "manifest.json").read_bytes()).hexdigest()
    assert (output / "counts.txt").read_text() == counts
    previous = len(attempts)
    for bad in (output, home / "point", Path("relative")):
        with pytest.raises(ValueError):
            archive.backup(home, PROJECT, old, bad)
    assert len(attempts) == previous


def legacy_point(directory: Path) -> str:
    directory.mkdir(mode=0o700)
    contents = b"PGDMP-qa"
    counts = ("alembic_version|1\n" + "".join(f"item_{i}|0\n" for i in range(83))).encode()
    (directory / "management.dump").write_bytes(contents)
    (directory / "counts.txt").write_bytes(counts)
    meta = {"project": PROJECT, "site": "c" * 64, "revision": "20261231_61", "format": "sentinel-legacy-pg16-v1",
            "tables": 84, "rows": 1, "created_at": "2027-01-01T00:00:00+00:00",
            "archive_sha256": hashlib.sha256(contents).hexdigest(), "counts_sha256": hashlib.sha256(counts).hexdigest()}
    raw = json.dumps(meta).encode()
    (directory / "manifest.json").write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


@pytest.mark.parametrize("file", ["management.dump", "counts.txt", "manifest.json", "unexpected"])
def test_offline_import_rejects_mismatched_or_extra_media(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                         file: str) -> None:
    point = tmp_path / "point"
    pin = legacy_point(point)
    monkeypatch.setattr(legacy.site, "private", Mock())
    stream = BytesIO()
    counts = legacy.stage_point(point, pin, stream)
    assert counts["alembic_version"] == 1 and len(counts) == 84 and stream.read() == b"PGDMP-qa"
    with pytest.raises(ValueError):
        legacy.stage_point(point, "0" * 64, BytesIO())
    (point / file).write_bytes(b"changed")
    with pytest.raises(ValueError):
        legacy.stage_point(point, pin, BytesIO())


def test_rehearsal_cannot_import_over_live_or_multihost_site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "site"
    home.mkdir()
    media = tmp_path / "media"
    pin = legacy_point(media)
    monkeypatch.setattr(legacy.site, "load", Mock(return_value=({"mode": "multi", "phase": "ready"}, {})))
    monkeypatch.setattr(legacy.site, "locked", Mock(return_value=nullcontext()))
    monkeypatch.setattr(legacy.site, "private", Mock())
    monkeypatch.setattr(legacy.platform, "docker", Mock(side_effect=AssertionError("unexpected Docker operation")))
    with pytest.raises(ValueError, match="single"):
        legacy.rehearse(home, media, pin)
    with pytest.raises(ValueError, match="separate"):
        legacy.rehearse(home, home / "point", pin)
