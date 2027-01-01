from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import source_install as source  # noqa: E402


def test_repository_entry_is_plain_shell_without_media() -> None:
    raw = (ROOT / "install.sh").read_bytes()
    assert raw.startswith(b"#!/bin/bash\n") and len(raw) < 8192
    assert b"\x00" not in raw and b"\r" not in raw and b"@SHA256@" not in raw


def test_check_does_not_use_docker_or_create_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    launch = Mock(side_effect=AssertionError("preflight attempted a build"))
    monkeypatch.setattr(subprocess, "run", launch)
    target = tmp_path / "new site"
    assert source.main(["single", "--home", str(target), "--check"]) == 0
    assert not target.exists()
    assert not launch.called


def test_existing_home_and_missing_multi_config_are_refused(tmp_path: Path) -> None:
    assert source.main(["single", "--home", str(tmp_path), "--check"]) != 0
    with pytest.raises(SystemExit):
        source.main(["multi", "--home", str(tmp_path / "missing"), "--check"])


def test_external_database_install_never_pulls_local_postgres(monkeypatch: pytest.MonkeyPatch) -> None:
    image_id = "sha256:" + "a" * 64
    docker = Mock(return_value=image_id)
    monkeypatch.setattr(source.platform, "docker", docker)
    services = {"backend": {}, "frontend": {}}
    source.build_images(services)
    assert all(s["image"] == image_id for s in services.values())
    assert all("postgres:16-alpine" not in call.args for call in docker.call_args_list)
