from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import platform_maintenance as admin  # noqa: E402
import platform_site as site  # noqa: E402
import platform_requests as requests  # noqa: E402
import platform_setup as platform  # noqa: E402
import platform_snapshot_runtime as pg  # noqa: E402
import platform_rollout as rollout  # noqa: E402


def example(tmp_path: Path) -> tuple[dict, dict]:
    args = platform.parse(["single", "--home", str(tmp_path / "new")])
    plan = platform.build(args, None)
    for i, service in enumerate(plan.compose["services"].values()):
        service["image"] = "sha256:" + str(i) * 64
    state = dict(plan.summary, phase="ready", revision="source")
    return state, plan.compose


def test_layout_for_another_project_or_foreign_mount_refused(tmp_path: Path) -> None:
    state, config = example(tmp_path)
    site.validate_layout(state, config)
    with pytest.raises(ValueError):
        site.validate_layout(dict(state, project="ops" + "3" * 20), config)
    config["services"]["backend"]["volumes"].append("/var/run/docker.sock:/var/run/docker.sock")
    with pytest.raises(ValueError):
        site.validate_layout(state, config)


def test_wrong_confirmation_cannot_trigger_any_mutation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state, config = example(tmp_path)
    cmd = Mock(side_effect=AssertionError("called Docker"))
    monkeypatch.setattr(platform, "docker", cmd)
    args = admin.options(["uninstall", "--home", str(tmp_path), "--confirm", "other"])
    with pytest.raises(ValueError):
        admin.dispatch(tmp_path, state, config, args)
    cmd.assert_not_called()


def test_missing_volume_fails_closed_before_reinstall(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state, config = example(tmp_path)
    state["phase"] = "detached"
    cmd = Mock(side_effect=RuntimeError("volume missing"))
    monkeypatch.setattr(platform, "docker", cmd)
    with pytest.raises(RuntimeError):
        site.require_volumes(state, config)
    assert cmd.call_args.args[:2] == ("volume", "inspect")


def test_reject_replayed_expired_or_injected_request(tmp_path: Path) -> None:
    state, _ = example(tmp_path)
    state["version"] = "a" * 32
    now = datetime.now(timezone.utc)
    body = dict(action="backup", target=None, revision=state["version"], actor="admin", requested_at=now.isoformat())
    requests.validate(body, state)
    for edit in [{"revision": "b" * 32}, {"action": "uninstall"}, {"extra": "./wrong"},
                 {"requested_at": (now - timedelta(minutes=31)).isoformat()},
                 {"requested_at": (now + timedelta(minutes=5)).isoformat()}, {"target": "../evil"}]:
        with pytest.raises(ValueError):
            requests.validate({**body, **edit}, state)


def test_original_and_recovered_volume_mappings_are_site_specific(tmp_path: Path) -> None:
    state, config = example(tmp_path)
    new_volume = state["project"] + "_restore_" + "1" * 24
    assert site.mapping(state, new_volume) == {"name": new_volume, "external": True}
    assert site.mapping(state, state["project"] + "_database") == config["volumes"]["database"]
    with pytest.raises(ValueError):
        site.mapping(state, "linux-vuln-sentinel_postgres_data")


def test_status_projection_excludes_secrets_and_physical_ids(tmp_path: Path) -> None:
    state, _ = example(tmp_path)
    key = "a" * 32
    state.update(version="b" * 32, candidate={"id": key, "volume": "sensitive"},
                 points=[{"id": key, "created_at": "2027-01-01T00:00:00Z", "rows": 1, "tables": 84,
                          "manifest_sha256": "sensitive"}])
    result = requests.view(state)
    assert result["phase"] == "prepared" and result["candidate"] == key
    assert "sensitive" not in json.dumps(result)


def test_busy_application_jobs_block_maintenance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state, config = example(tmp_path)
    monkeypatch.setattr(site, "containers", Mock(return_value={"backend": "b" * 64}))
    monkeypatch.setattr(platform, "docker", Mock(side_effect=["1", "0"]))
    with pytest.raises(ValueError, match="active tasks"):
        site.idle(state, config)
    site.idle(state, config)


def test_snapshot_accepts_actual_installer_database_environment(tmp_path: Path) -> None:
    args = platform.parse(["single", "--home", str(tmp_path / "new")])
    plan = platform.build(args, None)
    plan.compose["services"]["postgres"]["image"] = "sha256:" + "a" * 64
    args.home.mkdir(mode=0o700)
    cfg = args.home / "compose.json"
    cfg.write_text(json.dumps(plan.compose))
    cfg.chmod(0o600)
    env = args.home / "database.env"
    env.write_text(plan.database_env)
    env.chmod(0o600)
    plan.summary["compose_sha256"] = platform.digest(cfg)
    assert pg.check_home(args.home, plan.summary)[1] == plan.name + "_database"


def test_identity_mismatch_refuses_before_session_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    revoke = Mock()
    monkeypatch.setattr(rollout.snapshot, "identity", Mock(return_value="345"))
    monkeypatch.setattr(rollout.snapshot, "revoke_sessions", revoke)
    with pytest.raises(ValueError):
        rollout.authorize_database("cid", "123")
    revoke.assert_not_called()


def test_after_switch_old_points_do_not_offer_unusable_restore(tmp_path: Path) -> None:
    state, _ = example(tmp_path)
    state.update(version="a" * 32, active_volume=state["project"] + "_restore_" + "1" * 24,
                 points=[{"volume": state["project"] + "_database"}])
    assert requests.view(state)["points"] == []
