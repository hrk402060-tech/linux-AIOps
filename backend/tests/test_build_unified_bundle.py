"""Exercise the single executable distribution using tiny, inert runtimes."""
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
from zipfile import ZipFile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import build_unified_bundle as build  # noqa: E402


def sample(folder: Path, edition: str, damaged: bool = False) -> Path:
    path = folder / (edition + ".tar.gz")
    files = {"setup.html": b"previous guide", "images.tar": b"test only",
             f"scripts/{edition}_setup.py": f"print('{edition}')".encode()}
    files["files.json"] = json.dumps({k: hashlib.sha256(v).hexdigest() for k, v in files.items()}).encode()
    if damaged:
        files["images.tar"] = b"different"
    with tarfile.open(path, "w:gz") as tar:
        for name, data in files.items():
            item = tarfile.TarInfo(name)
            item.size = len(data)
            tar.addfile(item, BytesIO(data))
    path.with_suffix(".gz.sha256").write_text(hashlib.sha256(path.read_bytes()).hexdigest() + "  " + path.name)
    return path


def test_real_zip_entry_and_unpacked_route_both_select_runtime(tmp_path: Path) -> None:
    path = tmp_path / "linux-ops.zip"
    inputs = {edition: sample(tmp_path, edition) for edition in ("platform", "management")}
    build.build(inputs, path, "a" * 40)
    with ZipFile(path) as archive:
        assert not any(x.endswith((".tar.gz", ".zip")) for x in archive.namelist())
        assert b"previous guide" not in archive.read("runtime/management/setup.html")
        archive.extractall(tmp_path / "open")
    for tool in (path, tmp_path / "open/setup.py"):
        for edition in inputs:
            args = ["--edition", edition] if edition == "management" else []
            check = subprocess.run([sys.executable, "-B", str(tool), "single", "--check",
                                    "--home", "/opt/new", *args], capture_output=True, timeout=20)
            assert check.returncode == 0 and check.stdout.strip() == edition.encode(), check.stderr
    with pytest.raises(FileExistsError):
        build.build(inputs, path, "a" * 40)


def test_invalid_runtime_cannot_leave_a_publishable_archive(tmp_path: Path) -> None:
    target = tmp_path / "linux-ops.zip"
    with pytest.raises(ValueError):
        build.build({"platform": sample(tmp_path, "platform", True),
                     "management": sample(tmp_path, "management")}, target, "c" * 40)
    assert not target.exists() and not target.with_suffix(".zip.sha256").exists()


def test_sh_contains_its_runtime_and_content_verification(tmp_path: Path) -> None:
    path = tmp_path / "install demo.sh"
    digest = build.build({key: sample(tmp_path, key) for key in ("platform", "management")}, path, "b" * 40)
    raw = path.read_bytes()
    assert raw.startswith(b"#!/bin/bash\n")
    assert hashlib.sha256(raw).hexdigest() == digest
    assert path.with_name(path.name + ".sha256").read_text() == f"{digest}  {path.name}\n"
    with ZipFile(path) as package:
        offset = min(entry.header_offset for entry in package.infolist())
        assert hashlib.sha256(raw[offset:]).hexdigest().encode() in raw[:offset]
        assert b"\r" not in raw[:offset]
        assert not any(f.endswith((".zip", ".tar.gz")) for f in package.namelist())
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o755
        for shell in ("sh", "bash"):
            result = subprocess.run([shell, str(path), "single", "--edition", "management", "--home",
                                     "/opt/with space", "--check"], capture_output=True, timeout=30)
            assert result.returncode == 0 and result.stdout.strip() == b"management"
        path.write_bytes(raw[:-1])
        assert subprocess.run(["sh", str(path), "--verify"], capture_output=True, timeout=30).returncode != 0
