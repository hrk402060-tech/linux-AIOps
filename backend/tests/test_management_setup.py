"""Exercise the two offline setup paths without Docker or cluster credentials."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
from unittest.mock import Mock

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))
try:
    import management_setup as setup
finally:
    sys.path.pop(0)


def site(mode: str = "cnpg") -> dict:
    images = {key: "registry.example.test/app/" + key + "@sha256:" + digit * 64
              for key, digit in zip(("api", "init", "web"), "123", strict=True)}
    db = {"mode": mode, "image": "registry.example.test/pg@sha256:" + "4" * 64, "storage_class": "db"}
    if mode == "external":
        db = {"mode": mode, "rw_host": "db.example.test", "failover_confirmed": True}
    return {"namespace": "station", "origin": "https://station.example.test", "images": images,
            "database": db, "backup_storage_class": "shared"}


def manifest(root: Path) -> None:
    checksum = {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in root.rglob("*") if p.is_file() and p.name != "files.json"}
    (root / "files.json").write_bytes(json.dumps(checksum).encode())


@pytest.fixture
def bundle(tmp_path: Path) -> Path:
    root = tmp_path / "bundle"
    (root / "scripts").mkdir(parents=True)
    for tool in ("setup", "install", "runtime", "ha", "ha_images", "backup"):
        name = f"management_{tool}.py"
        shutil.copyfile(SCRIPTS / name, root / "scripts" / name)
    for name in ("gateway.template", "gateway-pair.template", "web/management.html",
                 "sdk/uvicorn/__init__.py", "app/src/management_app.py"):
        path = root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(b"offline fixture")
    (root / "empty.dump").write_bytes(b"PGDMP" + bytes(80))
    ids = {name: "sha256:" + digit * 64 for name, digit in zip(("api", "web", "db"), "abc", strict=True)}
    (root / "images.json").write_bytes(json.dumps(ids).encode())
    tarfile.open(root / "images.tar", "w").close()
    manifest(root)
    return root


def invoke(bundle: Path, *options: str | Path, fail: bool = False) -> dict:
    # Omitting -B must not add Python bytecode to an otherwise valid package.
    cmd = [sys.executable, str(bundle / "scripts/management_setup.py"), *map(str, options)]
    result = subprocess.run(cmd, capture_output=True, timeout=20, cwd=bundle.parent,
                            env={**os.environ, "PATH": "", "KUBECONFIG": "never-read"})
    assert (result.returncode == 0) != fail, result.stderr
    assert b"private-test" not in result.stdout + result.stderr
    assert b"Traceback" not in result.stderr
    if fail:
        assert not result.stdout
        return {}
    return json.loads(result.stdout)


def test_single_check_is_offline_and_defaults_to_two_replicas(bundle: Path) -> None:
    home = bundle.parent / "station"
    result = invoke(bundle, "single", "--home", home, "--check")
    assert result["mode"] == "single" and result["status"] == "checked"
    assert result["origin"] == "http://127.0.0.1:18088" and result["replicas"] == 2
    assert not home.exists() and not list(bundle.rglob("__pycache__"))


def test_single_install_delegates_once_and_filters_output(bundle: Path, monkeypatch: pytest.MonkeyPatch,
                                                         capsys: pytest.CaptureFixture) -> None:
    home = bundle.parent / "station"
    install = Mock(return_value={"phase": "ready", "active": "a", "id": "a" * 32, "private": "private-test"})
    monkeypatch.setattr(setup.station, "BUNDLE", bundle)
    monkeypatch.setattr(setup.station, "install", install)
    monkeypatch.setattr(setup, "local_engine", Mock())
    assert setup.main(["single", "--home", str(home), "--port", "19001", "--api-replicas", "1"]) == 0
    install.assert_called_once_with(home, "127.0.0.1", 19001, 1)
    output = capsys.readouterr().out
    assert json.loads(output)["status"] == "installed" and "private-test" not in output


@pytest.mark.parametrize("options", [
    ["--port", "1023"], ["--bind", "0.0.0.0"], ["--bind", "255.255.255.255"], ["--bind", "host"],
    ["--api-replicas", "3"], ["--port", "2200", "--port=2100"], ["--check", "--check"],
    ["--config", "private-test"], ["--output", "unexpected"], ["--api-rep", "1"],
])
def test_single_refuses_invalid_or_mixed_options(bundle: Path, options: list[str]) -> None:
    home = bundle.parent / "station"
    invoke(bundle, "single", "--home", home, "--check", *options, fail=True)
    assert not home.exists()


def test_never_reaches_remote_docker_or_remote_context(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(setup.sys, "platform", "linux")
    monkeypatch.setattr(setup.os, "geteuid", lambda: 0, raising=False)
    inspect = Mock(return_value="ssh://db.example.test")
    monkeypatch.setattr(setup.station, "docker", inspect)
    monkeypatch.setenv("DOCKER_HOST", "tcp://db.example.test:2376")
    with pytest.raises(RuntimeError):
        setup.local_engine()
    inspect.assert_not_called()
    monkeypatch.delenv("DOCKER_HOST")
    with pytest.raises(RuntimeError):
        setup.local_engine()
    inspect.assert_called_once_with("context", "inspect", "--format", "{{.Endpoints.docker.Host}}")


def test_interrupted_manifest_publish_leaves_no_partial_directory(tmp_path: Path,
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    output = tmp_path / "plans"
    monkeypatch.setattr(setup, "publish", Mock(side_effect=OSError("filesystem interrupted")))
    with pytest.raises(OSError):
        setup.write_manifests(output, setup.ha.generate(site()))
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("mode", ["cnpg", "external"])
def test_multi_check_and_publish_exact_offline_manifests(bundle: Path, mode: str) -> None:
    config, output = bundle.parent / "site.json", bundle.parent / "manifests"
    config.write_bytes(json.dumps(site(mode)).encode())
    options = ["multi", "--config", config, "--output", output]
    result = invoke(bundle, *options, "--check")
    assert result["status"] == "checked" and result["deployed"] is False and not output.exists()
    result = invoke(bundle, *options)
    assert result["status"] == "rendered" and result["deployed"] is False
    contents = {p.name: p.read_bytes() for p in output.iterdir()}
    assert contents == setup.ha.generate(site(mode))
    assert result["sha256"] == {key: hashlib.sha256(data).hexdigest() for key, data in contents.items()}
    invoke(bundle, *options, fail=True)
    assert contents == {p.name: p.read_bytes() for p in output.iterdir()}


@pytest.mark.parametrize("case", ["missing", "extra", "duplicate", "invalid", "large", "linked", "mixed"])
def test_reject_missing_or_polluted_config(bundle: Path, case: str) -> None:
    config, output = bundle.parent / "site.json", bundle.parent / "manifests"
    data = json.dumps(site())
    if case == "duplicate":
        data = data.replace('"mode":', '"mode":"private-test","mode":')
    elif case == "extra":
        data = json.dumps({**site(), "token": "private-test"})
    elif case == "invalid":
        data = json.dumps({**site(), "database": {"mode": "external", "failover_confirmed": False}})
    elif case == "large":
        data += " " * 16384
    if case != "missing":
        config.write_bytes(data.encode())
    if case == "linked":
        (bundle.parent / "second.json").hardlink_to(config)
    extra = ["--bind", "127.0.0.1"] if case == "mixed" else []
    invoke(bundle, "multi", "--config", config, "--output", output, *extra, fail=True)
    assert not output.exists()


def test_bad_targets_and_incomplete_inputs_do_not_create_directories(bundle: Path) -> None:
    for path in ("relative", bundle / "home", bundle.parent / "absent" / "home",
                 bundle.parent / "dir,ro", bundle.parent):
        invoke(bundle, "single", "--home", path, "--check", fail=True)
    invoke(bundle, "multi", "--check", fail=True)
    assert not (bundle / "home").exists()


@pytest.mark.parametrize("damage", ["changed", "unlisted", "missing", "duplicate", "invalid_image"])
def test_both_plans_fail_closed_on_bad_package(bundle: Path, damage: str) -> None:
    if damage == "changed":
        (bundle / "gateway.template").write_bytes(b"edited")
    elif damage == "unlisted":
        (bundle / "private-test").write_bytes(b"unexpected")
    elif damage == "missing":
        (bundle / "empty.dump").unlink()
        manifest(bundle)
    elif damage == "duplicate":
        names = bundle / "files.json"
        names.write_bytes(b'{"images.tar":"private-test",' + names.read_bytes()[1:])
    else:
        (bundle / "images.json").write_bytes(b'{"api":"latest"}')
        manifest(bundle)
    config, output = bundle.parent / "site.json", bundle.parent / "new"
    config.write_bytes(json.dumps(site()).encode())
    invoke(bundle, "single", "--home", output, "--check", fail=True)
    invoke(bundle, "multi", "--config", config, "--output", output, fail=True)
    assert not output.exists()
