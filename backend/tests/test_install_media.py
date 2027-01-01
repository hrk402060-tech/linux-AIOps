from hashlib import sha256
import json
from pathlib import Path
import stat
import sys
from types import SimpleNamespace
import warnings
from zipfile import ZipFile, ZipInfo

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy/unified"))
import install_media as media  # noqa: E402


def sample() -> dict[str, bytes]:
    files = {}
    pins = {}
    for key in ("management", "platform"):
        body = {f"scripts/{key}_setup.py": b"pass\n", "images.tar": key.encode()}
        if key == "platform":
            body["scripts/platform_preflight.py"] = b"pass\n"
        raw = json.dumps({k: sha256(v).hexdigest() for k, v in body.items()}).encode()
        pins[key] = sha256(raw).hexdigest()
        body["files.json"] = raw
        files.update({f"runtime/{key}/{k}": v for k, v in body.items()})
    return {**files, "release.json": json.dumps({"manifests": pins}).encode()}


def archive(root: Path, files: dict[str, bytes]) -> Path:
    path = root / "linux-ops.zip"
    with ZipFile(path, "x") as stream:
        for key, value in files.items():
            stream.writestr(key, value)
    return path


def test_extract_only_active_runtime_and_clean_on_abort(tmp_path: Path) -> None:
    payload = sample()
    payload["runtime/management/images.tar"] = b"ignored"
    path = archive(tmp_path, payload)
    with pytest.raises(KeyboardInterrupt):
        with media.unpack(path, "platform") as folder:
            assert (folder / "images.tar").read_bytes() == b"platform"
            assert not (folder / "scripts/management_setup.py").exists()
            assert not (folder / "runtime").exists()
            raise KeyboardInterrupt
    assert not folder.exists()
    with pytest.raises(ValueError), media.unpack(path, "management"):
        pytest.fail("modified image accepted")


@pytest.mark.parametrize("member", ["images.tar", "files.json", "extra.py", "../outside", "/absolute",
                                     "scripts\\bad.py", "scripts/../path", "scripts/INSTALL.PY:bad"])
def test_changed_or_extra_files_are_rejected(tmp_path: Path, member: str) -> None:
    items = sample()
    items["runtime/platform/" + member] = b"changed"
    path = archive(tmp_path, items)
    with pytest.raises(ValueError), media.unpack(path, "platform"):
        pytest.fail("invalid archive accepted")


def test_duplicate_or_symlink_refused(tmp_path: Path) -> None:
    path = archive(tmp_path, sample())
    with warnings.catch_warnings(), ZipFile(path, "a") as stream:
        warnings.simplefilter("ignore", UserWarning)
        stream.writestr("runtime/platform/images.tar", b"platform")
    with pytest.raises(ValueError), media.unpack(path, "platform"):
        pytest.fail("duplicate accepted")
    items = sample()
    raw = items.pop("runtime/management/images.tar")
    tmp_path.joinpath("b").mkdir()
    path = archive(tmp_path / "b", items)
    with ZipFile(path, "a") as stream:
        link = ZipInfo("runtime/management/images.tar")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        stream.writestr(link, raw)
    with pytest.raises(ValueError), media.unpack(path, "management"):
        pytest.fail("symbolic link accepted")


def test_unzipped_matches_archive_and_fails_on_changed_manifest(tmp_path: Path) -> None:
    path = archive(tmp_path, sample())
    with ZipFile(path) as stream:
        stream.extractall(tmp_path)
    assert media.directory(tmp_path, "platform") == tmp_path / "runtime/platform"
    (tmp_path / "runtime/platform/files.json").write_text("{}")
    with pytest.raises(ValueError):
        media.directory(tmp_path, "platform")
    with pytest.raises(ValueError):
        media.directory(tmp_path, "../../other")


def complete() -> dict[str, bytes]:
    return {**sample(), "index.html": b"home", "setup.py": b"pass\n", "install_media.py": b"pass\n",
            "__main__.py": b"pass\n", "docs/unified-setup.md": b"guide", "scripts/volume.py": b"tool"}


def loader(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    monkeypatch.setattr(media, "__loader__", SimpleNamespace(archive=str(path)))


def test_export_prefixed_archive_verifies_both_runtimes_and_never_overwrites(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    items = complete()
    path = archive(tmp_path, items)
    path.write_bytes(b"#!/bin/sh\nexit 0\n" + path.read_bytes())
    loader(monkeypatch, path)
    target = tmp_path / "export"
    assert media.export_payload(target) == len(items)
    assert {f.relative_to(target).as_posix(): f.read_bytes() for f in target.rglob("*") if f.is_file()} == items
    if sys.platform == "linux":
        assert stat.S_IMODE((target / "runtime/platform/scripts/platform_preflight.py").stat().st_mode) == 0o644
    (target / "index.html").write_bytes(b"original")
    with pytest.raises((ValueError, OSError)):
        media.export_payload(target)
    assert (target / "index.html").read_bytes() == b"original"


@pytest.mark.parametrize("entry", ["../outside", "docs/../hack", "/outside", "data\\item", "bad:name", "x//z",
                                    "runtime/platform/images.tar", "runtime/management/images.tar"])
def test_export_rejects_unsafe_or_damaged_payloads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entry: str,
) -> None:
    loader(monkeypatch, archive(tmp_path, {**complete(), entry: b"changed"}))
    with pytest.raises(ValueError):
        media.export_payload(tmp_path / "target")
    assert {p.name for p in tmp_path.iterdir()} == {"linux-ops.zip"}


@pytest.mark.parametrize("defect", ["duplicate", "link", "toolarge", "missing", "parent_link"])
def test_export_stops_before_publishing_untrusted_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, defect: str,
) -> None:
    items = complete()
    if defect == "missing":
        del items["index.html"]
    path = archive(tmp_path, items)
    loader(monkeypatch, path)
    dest = tmp_path / "target"
    if defect == "toolarge":
        monkeypatch.setattr(media, "MAX_EXPORT_BYTES", 32)
    if defect == "parent_link":
        link = tmp_path / "link"
        link.symlink_to(tmp_path, target_is_directory=True)
        dest = link / "target"
    if defect in {"duplicate", "link"}:
        with warnings.catch_warnings(), ZipFile(path, "a") as stream:
            warnings.simplefilter("ignore", UserWarning)
            member = ZipInfo("docs/unified-setup.md" if defect == "duplicate" else "docs/linked")
            if defect == "link":
                member.external_attr = (stat.S_IFLNK | 0o777) << 16
            stream.writestr(member, b"item")
    with pytest.raises((ValueError, OSError)):
        media.export_payload(dest)
    assert not (tmp_path / "target").exists()
