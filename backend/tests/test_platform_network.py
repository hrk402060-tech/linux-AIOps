"""Source sites must keep the local database isolated across network changes."""
from copy import deepcopy
import json
from pathlib import Path
import sys
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import platform_maintenance as admin  # noqa: E402
import platform_setup as setup  # noqa: E402
import platform_site as site  # noqa: E402
import source_install as source  # noqa: E402


def example(tmp_path: Path) -> tuple[dict, dict]:
    args = setup.parse(["single", "--home", str(tmp_path / "site")])
    plan = setup.build(args, None)
    for i, v in enumerate(plan.compose["services"].values()):
        v["image"] = "sha256:" + str(i) * 64
    return {**plan.summary, "revision": "source", "phase": "ready"}, plan.compose


def test_egress_is_explicit_and_source_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "new"
    args = ["single", "--home", str(home), "--check"]
    monkeypatch.setattr(setup, "docker", Mock(side_effect=AssertionError("check ran docker")))
    assert source.install(args)["backend_network"] == "isolated"
    assert source.install([*args, "--backend-network=egress"])["backend_network"] == "egress"
    assert not home.exists()
    for opts in (["--backend-network=host"], ["--backend-network=egress", "--backend-network=isolated"]):
        with pytest.raises(SystemExit):
            source.install([*args, *opts])
    with pytest.raises(SystemExit):
        source.install(["multi", *args[1:], "--db-config=db", "--db-ca=ca", "--backend-network=egress"])
    with pytest.raises(SystemExit):
        setup.parse([*args, "--backend-network=egress"])


def test_source_build_adds_only_backend_egress(tmp_path: Path) -> None:
    args = setup.parse(["single", "--home", str(tmp_path / "new"), "--backend-network=egress"], source=True)
    plan = setup.build(args, None)
    assert plan.summary["backend_network"] == "egress"
    assert plan.compose["services"]["backend"]["networks"] == ["private", "web"]
    assert plan.compose["services"]["postgres"]["networks"] == ["private"]
    assert plan.compose["networks"]["private"] == {"internal": True}
    assert all("ports" not in plan.compose["services"][name] for name in ("backend", "postgres"))


@pytest.mark.parametrize("key,patch", [
    ("postgres", {"networks": ["private", "web"]}), ("postgres", {"ports": ["5432:5432"]}),
    ("backend", {"network_mode": "host"}), ("backend", {"networks": ["private", "web"]}),
    ("backend", {"privileged": True}), ("frontend", {"networks": ["web"]}),
])
def test_older_sites_default_to_isolated_and_reject_drift(tmp_path: Path, key: str, patch: dict) -> None:
    state, cfg = example(tmp_path)
    assert "backend_network" not in state
    site.validate_layout(state, cfg)
    cfg["services"][key].update(patch)
    with pytest.raises(ValueError):
        site.validate_layout(state, cfg)


def test_runtime_database_exposure_or_changed_bridge_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state, cfg = example(tmp_path)
    ids = {role: str(i) * 64 for i, role in enumerate(cfg["services"])}
    project = state["project"]
    nets = {project + "_private": {"NetworkID": "a" * 64}, project + "_web": {"NetworkID": "b" * 64}}
    network = {"a" * 64: {"internal": True, "network": "private"},
               "b" * 64: {"internal": False, "network": "web"}}
    services = {ids[role]: {"networks": {project + "_" + key: nets[project + "_" + key]
                                         for key in svc["networks"]}, "ports": {}, "privileged": False}
                for role, svc in cfg["services"].items()}

    def docker(*argv: str) -> str:
        if argv[0] == "network":
            item = network[argv[-1]]
            return json.dumps({**item, "project": project, "driver": "bridge", "name": project + "_" + item["network"]})
        return json.dumps(services[argv[-1]])

    monkeypatch.setattr(setup, "docker", docker)
    from platform_network import verify_runtime
    verify_runtime(state, cfg, ids)
    pg = services[ids["postgres"]]
    pg["ports"] = {"5432/tcp": [{"HostPort": "5432"}]}
    with pytest.raises(ValueError):
        verify_runtime(state, cfg, ids)
    pg["ports"] = {}
    network["a" * 64]["internal"] = False
    with pytest.raises(ValueError):
        verify_runtime(state, cfg, ids)
    network["a" * 64]["internal"] = True
    pg["networks"] = nets
    with pytest.raises(ValueError):
        verify_runtime(state, cfg, ids)


def test_switch_back_preserves_database_and_release(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state, cfg = example(tmp_path)
    state.update(release="b" * 64, rollback={"id": "c" * 32})
    original = deepcopy(cfg)
    monkeypatch.setattr(admin.requests, "read", Mock(return_value=None))
    monkeypatch.setattr(setup, "docker", Mock(side_effect=["True", "False"]))
    monkeypatch.setattr(site, "running", Mock(return_value={"postgres": "pg", "backend": "api"}))
    monkeypatch.setattr(site, "idle", Mock())
    for name in ("checkpoint", "stop", "up", "set_config"):
        monkeypatch.setattr(admin.rollout, name, Mock())
    for target in ("egress", "isolated"):
        cmd = admin.options(["set-network", "--home", str(tmp_path), "--confirm", state["project"], "--target", target])
        result = admin.dispatch(tmp_path, state, cfg, cmd)
        assert result["backend_network"] == state["backend_network"] == target
        assert cfg["services"]["postgres"] == original["services"]["postgres"]
        assert state["release"] == "b" * 64 and state["rollback"]["id"] == "c" * 32
        assert "--no-deps" in admin.rollout.up.call_args.args
        site.validate_layout(state, cfg)
    assert cfg == original
    assert admin.rollout.checkpoint.call_count == 2


def test_switch_requires_correct_confirmation_idle_and_no_request(tmp_path: Path,
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    state, cfg = example(tmp_path)
    checkpoint = Mock(side_effect=AssertionError("unexpected change"))
    monkeypatch.setattr(admin.requests, "read", Mock(return_value=None))
    monkeypatch.setattr(admin.rollout, "checkpoint", checkpoint)
    monkeypatch.setattr(site, "running", Mock(return_value={}))
    monkeypatch.setattr(site, "idle", Mock(side_effect=ValueError("busy")))
    args = admin.options(["set-network", "--home", str(tmp_path), "--confirm", "wrong", "--target", "egress"])
    with pytest.raises(ValueError, match="confirmation"):
        admin.dispatch(tmp_path, state, cfg, args)
    args.confirm = state["project"]
    with pytest.raises(ValueError, match="busy"):
        admin.dispatch(tmp_path, state, cfg, args)
    monkeypatch.setattr(admin.requests, "read", Mock(return_value={"action": "backup"}))
    with pytest.raises(ValueError, match="pending"):
        admin.dispatch(tmp_path, state, cfg, args)
    checkpoint.assert_not_called()


def test_network_health_failure_uses_recovery_journal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state, cfg = example(tmp_path)
    cmd = admin.options(["set-network", "--home", str(tmp_path), "--confirm", state["project"], "--target", "egress"])
    monkeypatch.setattr(site, "running", Mock(side_effect=[{}, RuntimeError("unhealthy")]))
    monkeypatch.setattr(site, "idle", Mock())
    monkeypatch.setattr(admin.requests, "read", Mock(return_value=None))
    monkeypatch.setattr(admin.requests, "record", Mock())
    for name in ("stop", "up", "set_config", "recover"):
        monkeypatch.setattr(admin.rollout, name, Mock())
    journal = tmp_path / admin.rollout.JOURNAL
    monkeypatch.setattr(site, "replace", lambda path, data: path.write_text(json.dumps(data)))
    with pytest.raises(RuntimeError, match="unhealthy"):
        admin.transaction(tmp_path, state, cfg, cmd)
    saved = json.loads(journal.read_text())
    assert saved["compose"]["services"]["backend"]["networks"] == ["private"]
    assert saved["state"].get("backend_network", "isolated") == "isolated"
    admin.rollout.recover.assert_called_once_with(tmp_path, state["project"])


def test_unusable_egress_route_does_not_commit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state, cfg = example(tmp_path)
    args = admin.options(["set-network", "--home", str(tmp_path), "--confirm", state["project"], "--target", "egress"])
    monkeypatch.setattr(site, "running", Mock(return_value={"backend": "a" * 64}))
    monkeypatch.setattr(site, "idle", Mock())
    monkeypatch.setattr(admin.requests, "read", Mock(return_value=None))
    monkeypatch.setattr(admin.requests, "record", Mock())
    monkeypatch.setattr(setup, "docker", Mock(return_value="False"))
    monkeypatch.setattr(site, "replace", lambda path, data: path.write_text(json.dumps(data)))
    for name in ("stop", "up", "set_config", "recover", "completed"):
        monkeypatch.setattr(admin.rollout, name, Mock())
    with pytest.raises(ValueError, match="route"):
        admin.transaction(tmp_path, state, cfg, args)
    admin.rollout.completed.assert_not_called()
    admin.rollout.recover.assert_called_once_with(tmp_path, state["project"])
