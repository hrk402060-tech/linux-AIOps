from hashlib import sha256
import json
from pathlib import Path
import stat
import sys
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
