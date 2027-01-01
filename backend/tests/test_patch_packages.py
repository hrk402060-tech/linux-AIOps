from unittest.mock import Mock

import pytest

from src.services import apt_patch, rpm_patch

OLD = "1:3.0.2-0ubuntu1.1"
NEW = "1:3.0.2-0ubuntu1.2"


def _installed(version: str) -> str:
    return f"openssl\t{version}\tamd64\tinstall ok installed\n"


def _plan(current: str, target: str) -> str:
    return (
        f"Inst openssl [{current}] ({target} Ubuntu:22.04/jammy-security [amd64])\n"
        f"Conf openssl ({target} Ubuntu:22.04/jammy-security [amd64])\n"
    )


def _apt_steps(current: str, target: str) -> list[tuple[int, str]]:
    return [
        (0, _installed(current)), (0, ""),
        (0, f"openssl:amd64 | {target} | https://repo.invalid stable/main amd64 Packages\n"),
        (0, _plan(current, target)), (0, ""), (0, _installed(target)),
    ]


def test_apt_update_and_rollback_use_only_verified_package_and_arch(monkeypatch: pytest.MonkeyPatch) -> None:
    run = Mock(side_effect=_apt_steps(OLD, NEW) + _apt_steps(NEW, OLD))
    monkeypatch.setattr(apt_patch, "_run", run)
    applied = apt_patch.update_package(Mock(), "openssl", OLD, NEW)
    assert (applied.manager, applied.arch, applied.before, applied.after) == ("apt", "amd64", OLD, NEW)
    restored = apt_patch.rollback_package(Mock(), applied)
    assert (restored.before, restored.after) == (NEW, OLD)
    commands = [call.args[1] for call in run.call_args_list]
    assert f"{OLD} lt {NEW}" in commands[1] and f"{OLD} lt {NEW}" in commands[7]
    for offset, version in [(0, NEW), (6, OLD)]:
        assert "--simulate" in commands[offset + 3]
        change = commands[offset + 4]
        assert "--simulate" not in change and "flock -n" in change
        assert "--only-upgrade" in change and "--no-remove" in change
        assert "AllowUnauthenticated=false" in change and "--allow-unauthenticated" not in change
        assert f"openssl:amd64={version}" in change
        assert ("--allow-downgrades" in change) == (offset == 6)


@pytest.mark.parametrize(("step", "result"), [
    (0, (0, _installed(OLD) * 2)),
    (0, (0, _installed(OLD).replace("install ok", "hold ok"))),
    (0, (0, _installed(NEW))),
    (1, (1, "")),
    (2, (0, f"openssl | {NEW}.1 | https://repo.invalid stable/main amd64 Packages\n")),
    (3, (0, _plan(OLD, NEW) + "Remv other [1]\n")),
    (3, (0, _plan(OLD, NEW) + "Inst other [1] (2 [amd64])\n")),
    (3, (0, _plan(OLD, NEW).replace("amd64", "arm64"))),
    (3, (0, _plan(OLD, NEW).replace(OLD, "1.0"))),
    (3, (0, "")),
])
def test_apt_unsafe_candidate_or_transaction_never_writes(
    step: int, result: tuple[int, str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    steps = _apt_steps(OLD, NEW)
    steps[step] = result
    run = Mock(side_effect=steps)
    monkeypatch.setattr(apt_patch, "_run", run)
    with pytest.raises(rpm_patch.PatchUpdateError) as error:
        apt_patch.update_package(Mock(), "openssl", OLD, NEW)
    assert not error.value.verify_required and run.call_count == step + 1


@pytest.mark.parametrize(("name", "version"), [
    ("*", OLD), ("openssl-", OLD), ("openssl+", OLD), ("openssl:arm64", OLD),
    ("openssl;id", OLD), ("--allow-unauthenticated", OLD), ("openssl", f"{OLD}/testing"),
    ("openssl", "--other"), ("openssl", f"{OLD}\n"), ("openssl", NEW),
])
def test_apt_invalid_package_or_version_is_blocked_locally(
    name: str, version: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = Mock()
    monkeypatch.setattr(apt_patch, "_run", run)
    with pytest.raises(rpm_patch.PatchUpdateError):
        apt_patch.update_package(Mock(), name, version, NEW)
    run.assert_not_called()


@pytest.mark.parametrize("step,result", [(4, TimeoutError()), (4, (100, "")), (5, (0, _installed(OLD)))])
def test_apt_dispatch_failure_is_uncertain(
    step: int, result: Exception | tuple[int, str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    steps: list[object] = list(_apt_steps(OLD, NEW))
    steps[step] = result
    monkeypatch.setattr(apt_patch, "_run", Mock(side_effect=steps))
    with pytest.raises(rpm_patch.PatchUpdateError) as error:
        apt_patch.update_package(Mock(), "openssl", OLD, NEW)
    assert error.value.verify_required


@pytest.mark.parametrize("epoch", ["0", "2"])
def test_repoquery_does_not_use_rpm_only_epoch_tag(epoch: str, monkeypatch: pytest.MonkeyPatch) -> None:
    def repoquery(_client: object, command: str, _deadline: float) -> tuple[int, str]:
        # DNF 4 emits the RPM-only tag literally, even for matching artifacts.
        value = epoch if "%{epoch}" in command.lower() else "%{EPOCHNUM}"
        return 0, f"qa-marker\t{value}:1.0-2\tnoarch\n"

    monkeypatch.setattr(rpm_patch, "_run", repoquery)
    rpm_patch._require_exact_candidate(Mock(), "dnf", "qa-marker", f"{epoch}:1.0-2", "noarch", 1.0)
    with pytest.raises(rpm_patch.PatchUpdateError):
        rpm_patch._require_exact_candidate(Mock(), "dnf", "qa-marker", "3:1.0-2", "noarch", 1.0)


@pytest.mark.parametrize("manager", ["dnf", "yum"])
def test_rpm_rollback_rechecks_exact_original_evra(manager: str, monkeypatch: pytest.MonkeyPatch) -> None:
    old = (0, "openssl\t0:3.0.1-1.oe2403\tx86_64\n")
    new = (0, "openssl\t0:3.0.1-2.oe2403\tx86_64\n")
    run = Mock(side_effect=[
        old, (0, manager), new, (0, "-1"), _rpm_plan("3.0.1-2.oe2403", "Upgrade"), (0, ""), new,
        new, (0, manager), old, (0, "-1"), _rpm_plan("3.0.1-1.oe2403", "Downgrade"), (0, ""), old,
    ])
    monkeypatch.setattr(rpm_patch, "_run", run)
    applied = rpm_patch.update_package(Mock(), "openssl", "3.0.1-1.oe2403", "3.0.1-2.oe2403")
    restored = rpm_patch.rollback_package(Mock(), applied)
    assert restored.after == "0:3.0.1-1.oe2403" and restored.arch == "x86_64"
    assert "--assumeno" in run.call_args_list[11].args[1]
    rollback = run.call_args_list[12].args[1]
    assert "downgrade -- openssl-0:3.0.1-1.oe2403.x86_64" in rollback
    assert "gpgcheck=1" in rollback and "history" not in rollback


def _rpm_plan(version: str, action: str) -> tuple[int, str]:
    return 1, (
        f" openssl x86_64 {version} repo 123 k\nTransaction Summary\n==================\n"
        f"{action}  1 Package\n\nTotal download size: 123 k\nOperation aborted.\n"
    )


@pytest.mark.parametrize("step", [0, 1, 2, 3, 6])
def test_rpm_rollback_blocks_drift_and_ambiguous_verification(
    step: int, monkeypatch: pytest.MonkeyPatch,
) -> None:
    old, new = "openssl\t0:1.0-1\tx86_64\n", "openssl\t0:1.0-2\tx86_64\n"
    results = [(0, new), (0, "dnf"), (0, old), (0, "-1"), _rpm_plan("1.0-1", "Downgrade"), (0, ""), (0, old)]
    results[step] = (0, [new.replace("x86_64", "i386"), "yum", new, "1", "", "", old + new][step])
    run = Mock(side_effect=results)
    monkeypatch.setattr(rpm_patch, "_run", run)
    change = rpm_patch.PackageChange("openssl", "0:1.0-1", "0:1.0-2", "x86_64", "dnf")
    with pytest.raises(rpm_patch.PatchUpdateError) as error:
        rpm_patch.rollback_package(Mock(), change)
    assert error.value.verify_required == (step == 6)
    assert run.call_count == step + 1


@pytest.mark.parametrize("summary", [
    "Downgrade  2 Packages", "Downgrade  1 Package\nInstall 1 Package", "Downgrade 1 Package (+1 dependency)",
    "Reinstall 1 Package", "", "Downgrade 1 Package\nRemove 1 Package",
])
def test_rpm_rollback_rejects_additional_packages_before_dispatch(
    summary: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    old, new = "openssl\t0:1.0-1\tx86_64\n", "openssl\t0:1.0-2\tx86_64\n"
    plan = _rpm_plan("1.0-1", "Downgrade")[1].replace("Downgrade  1 Package", summary)
    run = Mock(side_effect=[(0, new), (0, "dnf"), (0, old), (0, "-1"), (1, plan)])
    monkeypatch.setattr(rpm_patch, "_run", run)
    change = rpm_patch.PackageChange("openssl", "0:1.0-1", "0:1.0-2", "x86_64", "dnf")
    with pytest.raises(rpm_patch.PatchUpdateError) as error:
        rpm_patch.rollback_package(Mock(), change)
    assert not error.value.verify_required
    assert "--assumeno" in run.call_args_list[-1].args[1]
    assert all(" -y " not in call.args[1] for call in run.call_args_list)
