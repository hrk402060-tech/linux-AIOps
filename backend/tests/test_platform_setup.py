"""A new site must never reuse old credentials, a database, or a Compose project."""
import argparse
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import platform_setup as setup  # noqa: E402
from platform_layout import build, database_config, validate  # noqa: E402


def opts(tmp_path: Path) -> argparse.Namespace:
    return setup.parse(["single", "--home", str(tmp_path / "new-site")])


def test_two_fresh_sites_have_unique_projects_volumes_and_bootstrap_secrets(tmp_path: Path) -> None:
    args = opts(tmp_path)
    validate(args)
    first = build(args, None)
    second = build(args, None)
    assert first.name != second.name
    assert first.login != second.login and len(first.login) >= 24
    assert first.login not in json.dumps(first.compose)
    assert first.login not in json.dumps(first.summary)
    assert set(first.compose["services"]) == {"postgres", "backend", "frontend"}
    assert not any("external" in value or "name" in value for value in first.compose["volumes"].values())
    assert first.compose["services"]["frontend"]["ports"] == ["127.0.0.1:18163:80"]
    assert "linux-vuln-sentinel_postgres_data" not in json.dumps(first.compose)
    assert all("build" not in s and s["pull_policy"] == "never" for s in first.compose["services"].values())
    assert "ports" not in first.compose["services"]["postgres"]
    assert "ports" not in first.compose["services"]["backend"]


@pytest.mark.parametrize("flag,value", [
    ("bind", "0.0.0.0"), ("bind", "127.0.0.1:1111"), ("port", 65536), ("port", 443),
    ("home", Path("relative")), ("home", Path("/opt/linux-ops-platform")), ("home", Path("..")),
    ("bind", "192.0.2.1"), ("bind", "0.1.2.3"), ("bind", "172.32.0.1"),
])
def test_invalid_destinations_fail_before_start(tmp_path: Path, flag: str, value: object) -> None:
    args = opts(tmp_path)
    setattr(args, flag, value)
    with pytest.raises(ValueError):
        validate(args)


def test_existing_home_is_untouched(tmp_path: Path) -> None:
    args = opts(tmp_path)
    args.home.mkdir()
    marker = args.home / "existing"
    marker.write_text("keep")
    with pytest.raises(ValueError):
        validate(args)
    assert marker.read_text() == "keep"


def test_mixed_flags_cannot_silently_change_topology(tmp_path: Path) -> None:
    home = str(tmp_path / "site")
    with pytest.raises(SystemExit):
        setup.parse(["multi", "--home", home])
    with pytest.raises(SystemExit):
        setup.parse(["single", "--home", home, "--db-config", "/some/file"])
    with pytest.raises(SystemExit):
        setup.parse(["single", "--home", home, "--port", "18163", "--port", "18164"])


def external() -> dict[str, object]:
    return {"host": "pg1.lab.internal", "port": 5432, "user": "site_owner", "database": "site_qa",
            "password": "a" * 32, "database_oid": 16500}


@pytest.mark.parametrize("key,value", [
    ("user", "postgres"), ("port", True), ("host", "db?sslmode=disable"), ("database", "postgres"),
    ("database_oid", 0), ("password", "bad\nPGHOST=other"), ("sslmode", "disable"),
])
def test_external_connection_contract_rejects_misconfiguration(key: str, value: object) -> None:
    with pytest.raises(ValueError):
        database_config(json.dumps({**external(), key: value}))


def test_external_site_never_creates_local_db_or_disables_tls(tmp_path: Path) -> None:
    args = setup.parse(["multi", "--home", str(tmp_path / "host"), "--db-config", "/srv/db.json",
                        "--db-ca", "/srv/db-ca.crt"])
    db = database_config(json.dumps(external()))
    site = build(args, db)
    assert set(site.compose["services"]) == {"backend", "frontend"}
    assert "PGSSLMODE=verify-full" in site.backend_env and "PGSSLROOTCERT=" in site.backend_env
    assert db["password"] not in json.dumps(site.summary)
    assert "database" not in site.compose["volumes"]


def test_duplicate_external_key_is_rejected() -> None:
    with pytest.raises(ValueError):
        database_config('{"port":5433,' + json.dumps(external())[1:])


def test_only_an_isolated_link_may_be_used_for_a_database_rehearsal(tmp_path: Path) -> None:
    args = opts(tmp_path)
    args.mode = "multi"
    for bad in ("host", "bridge", "linux-vuln-sentinel_default", "../secret", "--network"):
        with pytest.raises(ValueError):
            database_config(json.dumps({**external(), "lab_link": bad}))
    link = "ops-lab-" + "9" * 16
    site = build(args, database_config(json.dumps({**external(), "lab_link": link})))
    assert site.compose["networks"]["private"] == {"external": True, "name": link}
    assert site.summary["lab"] is True


def test_refuse_changed_install_media_before_running_docker(tmp_path: Path) -> None:
    files = {"images.tar", "release.json", "scripts/platform_setup.py", "scripts/platform_layout.py",
             "scripts/platform_preflight.py", "docs/platform-setup.md", "setup.html"}
    for entry in files:
        (tmp_path / entry).parent.mkdir(exist_ok=True)
        (tmp_path / entry).write_bytes(b"test")
    (tmp_path / "files.json").write_text(json.dumps({key: setup.digest(tmp_path / key) for key in files}))
    (tmp_path / "images.tar").write_bytes(b"changed")
    with pytest.raises(ValueError, match="damaged"):
        setup.verify_package(tmp_path)
