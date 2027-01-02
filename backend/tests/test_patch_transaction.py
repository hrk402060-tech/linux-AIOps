from unittest.mock import Mock

import pytest

from src.models.vulnerability import VulnerabilityFinding
from src.services import apt_patch, patch_transaction as tx, rpm_patch


def _rows() -> list[VulnerabilityFinding]:
    return [VulnerabilityFinding(
        package_name=package, installed_version="1.0-1", fixed_version="1.0-2",
        conclusion="confirmed", confidence="high", knowledge_version="kb",
    ) for package in ("qa-one", "qa-two")]


def _plan(manager: str, rollback: bool) -> str:
    old, new = ("1.0-2", "1.0-1") if rollback else ("1.0-1", "1.0-2")
    if manager == "apt":
        candidate = f"({new} Debian:stable [amd64])"
        return (f"Inst qa-one [{old}] {candidate}\nInst qa-two:amd64 [{old}] {candidate}\n"
                f"Conf qa-two {candidate}\nConf qa-one {candidate}\n")
    action = "Downgrade" if rollback else "Upgrade"
    return (f"qa-one noarch {new} repo 1 k\nqa-two noarch {new} repo 1 k\n"
            f"Transaction Summary\n=====\n{action} 2 Packages\n\nOperation aborted.\n")


def _runner(manager: str, rollback: bool, plan: str, monkeypatch: pytest.MonkeyPatch) -> Mock:
    old, new = ("1.0-2", "1.0-1") if rollback else ("1.0-1", "1.0-2")

    def fake(_client: object, command: str, deadline: float) -> tuple[int, str]:
        name = "qa-one" if "qa-one" in command else "qa-two"
        if " -y " in command:
            return 0, ""
        if "--simulate" in command or "--assumeno" in command:
            return int(manager != "apt"), plan
        if "dpkg-query" in command:
            return 0, f"{name}\t{old}\tamd64\tinstall ok installed\n"
        if "madison" in command:
            return 0, f"{name} | {new} | https://example.invalid/main amd64 Packages\n"
        if "command -v" in command:
            return 0, manager
        if "rpm -q" in command or "repoquery" in command:
            version = old if "rpm -q" in command else new
            return 0, f"{name}\t0:{version}\tnoarch\n"
        if "--eval" in command:
            return 0, "-1"
        return 0, ""

    runner = Mock(side_effect=fake)
    monkeypatch.setattr(rpm_patch, "_run", runner)
    monkeypatch.setattr(apt_patch, "_run", runner)
    return runner


@pytest.mark.parametrize("manager", ["apt", "dnf", "yum"])
@pytest.mark.parametrize("rollback", [False, True])
def test_exact_joint_transaction(manager: str, rollback: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    runner = _runner(manager, rollback, _plan(manager, rollback), monkeypatch)
    ssh = Mock()
    changes = tx.preview(ssh, _rows(), rollback, 100, apt=manager == "apt")
    assert tx.dispatch(ssh, changes, rollback, 100) == 0
    commands = [call.args[1] for call in runner.call_args_list]
    previews = [command for command in commands if "--assumeno" in command or "--simulate" in command]
    assert len(previews) == 1 and "qa-one" in previews[0] and "qa-two" in previews[0]
    assert "sudo -n" in commands[-1] and "flock -n" in commands[-1]
    assert sum(" -y " in cmd for cmd in commands) == 1
    version = "1.0-1" if rollback else "1.0-2"
    for name in ("qa-one", "qa-two"):
        spec = f"{name}:amd64={version}" if manager == "apt" else f"{name}-0:{version}.noarch"
        assert spec in previews[0] and spec in commands[-1]
    if manager == "apt":
        assert "--no-remove" in commands[-1] and "AllowUnauthenticated=false" in commands[-1]
        assert ("--allow-downgrades" in commands[-1]) == rollback
    else:
        assert "gpgcheck=1" in commands[-1] and "obsoletes=0" in commands[-1]
        assert ("downgrade" in commands[-1]) == rollback


@pytest.mark.parametrize("manager", ["apt", "dnf", "yum"])
@pytest.mark.parametrize("problem", ["dependency", "duplicate", "missing", "wrong", "arch"])
def test_unsafe_preview_never_dispatches(manager: str, problem: str, monkeypatch: pytest.MonkeyPatch) -> None:
    plan = _plan(manager, False)
    plans = {
        "dependency": plan + "Remv other [1]" if manager == "apt" else plan.replace("2 Packages", "2 Packages\nInstall 1 Package"),
        "duplicate": plan.replace("qa-one", "qa-two"), "missing": plan.splitlines()[0],
        "wrong": plan.replace("1.0-2", "1.0-3", 1),
        "arch": plan.replace("amd64" if manager == "apt" else "noarch", "i386", 1),
    }
    runner = _runner(manager, False, plans[problem], monkeypatch)
    with pytest.raises(rpm_patch.PatchUpdateError):
        tx.preview(Mock(), _rows(), False, 100, apt=manager == "apt")
    assert all(" -y " not in call.args[1] for call in runner.call_args_list)
