"""One package manager invocation for an exact, bounded set of binary packages."""
import re
import shlex

import paramiko

from src.models.vulnerability import VulnerabilityFinding
from src.services import apt_patch, rpm_patch
from src.services.rpm_patch import PackageChange, PatchUpdateError


def read_version(client: paramiko.SSHClient, row: PackageChange, deadline: float) -> tuple[str, str]:
    if row.manager == "apt":
        return apt_patch._installed(client, row.name, deadline)
    records = rpm_patch._installed(client, row.name, deadline)
    if len(records) != 1:
        raise PatchUpdateError(f"{row.name} 存在多个安装版本或架构，请人工核对")
    return records[0]


def _inspect(
    client: paramiko.SSHClient, item: VulnerabilityFinding, manager: str, rollback: bool, deadline: float,
) -> PackageChange:
    apt = manager == "apt"
    eligible = apt_patch.is_apt_advice if apt else rpm_patch.is_rpm_advice
    if not eligible(item):
        raise PatchUpdateError("缺少可安全核对的包名、版本或修复公告")
    original, fixed = item.installed_version, item.fixed_version
    if not apt:
        original, fixed = rpm_patch.normalize(original), rpm_patch.normalize(fixed)
    current, target = (fixed, original) if rollback else (original, fixed)
    name = item.package_name
    installed, arch = read_version(client, PackageChange(name, current, target, "", manager), deadline)
    if current != installed:
        raise PatchUpdateError(f"{name} 已安装版本不符，请先复扫")
    change = PackageChange(name, current, target, arch, manager)
    if apt:
        compare = shlex.join(["dpkg", "--compare-versions", original, "lt", fixed])
        if rpm_patch._run(client, compare, deadline)[0] != 0:
            raise PatchUpdateError(f"dpkg 未确认 {name} 为升级版本")
        apt_patch._require_candidate(client, change, deadline)
    else:
        if not rpm_patch._is_upgrade(client, original, fixed, deadline):
            raise PatchUpdateError(f"RPM 未确认 {name} 为升级版本")
        rpm_patch._require_exact_candidate(client, manager, name, target, arch, deadline)
    return change


def _apt_plan(plan: str, changes: list[PackageChange]) -> bool:
    actions = [line.strip() for line in plan.splitlines() if re.match(r"^\s*(Inst|Conf|Remv|Purg)\b", line)]
    if len(actions) != 2 * len(changes):
        return False
    for row in changes:
        package = re.escape(row.name)
        own = [line for line in actions if re.match(rf"^(Inst|Conf) {package}(?::|\s)", line)]
        if not apt_patch._single_change("\n".join(own), row):
            return False
    return True


def _rpm_plan(plan: str, changes: list[PackageChange], rollback: bool) -> bool:
    if plan.count("Transaction Summary") != 1:
        return False
    packages, summary = plan.split("Transaction Summary")
    expected = {row.name: (row.arch, row.after) for row in changes}
    for line in packages.splitlines():
        fields = line.split()
        if len(fields) >= 3 and rpm_patch._EVR.fullmatch(fields[2]):
            if expected.pop(fields[0], None) != (fields[1], rpm_patch.normalize(fields[2])):
                return False
    action = "Downgrade" if rollback else "(?:Upgrade|Update)"
    lines = summary.strip().splitlines()
    return bool(
        not expected and len(lines) >= 3 and re.fullmatch(r"=+", lines[0].strip())
        and re.fullmatch(rf"{action}\s+{len(changes)}\s+Package{'s' if len(changes) > 1 else ''}", lines[1].strip())
        and not lines[2].strip()
        and not re.search(r"(?m)^\s*(?:Install|Remove|Erase|Reinstall|Downgrade|Upgrade|Update)\s+\d+", "\n".join(lines[2:]))
        and re.search(r"Operation aborted|Exiting on user command", summary)
    )


def _args(changes: list[PackageChange], rollback: bool, simulate: bool) -> list[str]:
    if changes[0].manager != "apt":
        return rpm_patch._arguments(changes, rollback, simulate)
    args = apt_patch._arguments(changes[0], rollback=rollback, extra=tuple(changes[1:]))
    return ["apt-get", "--simulate" if simulate else "-y", *args]


def _guard(row: PackageChange) -> str:
    if row.manager == "apt":
        args = ["dpkg-query", "-W", f"-f={apt_patch._FORMAT}", "--", f"{row.name}:*"]
        expected = f"{row.name}\t{row.before}\t{row.arch}\tinstall ok installed"
    else:
        args = ["rpm", "-q", "--qf", rpm_patch._RPM_FORMAT, "--", row.name]
        expected = f"{row.name}\t{row.before}\t{row.arch}"
    return f'current=$({shlex.join(args)}) && [ "$current" = {shlex.quote(expected)} ] || exit 91'


def _command(changes: list[PackageChange], rollback: bool, simulate: bool) -> str:
    # Keep the shell unprivileged. Only the exact package manager command may use noninteractive sudo.
    steps = ['if [ "$(id -u)" = 0 ]; then set --; else set -- sudo -n --; fi']
    if not simulate:
        steps.extend(_guard(change) for change in changes)
    steps.append('exec "$@" ' + shlex.join(_args(changes, rollback, simulate)))
    return shlex.join(["flock", "-n", "/run/lock/linux-aiops-patch.lock", "sh", "-c", "\n".join(steps)])


def preview(
    client: paramiko.SSHClient, findings: list[VulnerabilityFinding], rollback: bool, deadline: float, *, apt: bool,
) -> list[PackageChange]:
    manager = "apt"
    if not apt:
        status, output = rpm_patch._run(client, rpm_patch._MANAGER, deadline)
        manager = output.strip()
        if status or manager not in {"dnf", "yum"}:
            raise PatchUpdateError("目标服务器没有可用的 YUM/DNF")
    changes = [_inspect(client, item, manager, rollback, deadline) for item in findings]
    code, plan = rpm_patch._run(client, _command(changes, rollback, True), deadline)
    valid = code == 0 and _apt_plan(plan, changes) if apt else code == 1 and _rpm_plan(plan, changes, rollback)
    if not valid:
        raise PatchUpdateError("联合预演未确认精确变更清单，请检查依赖、仓库、事务锁及执行权限")
    return changes


def dispatch(client: paramiko.SSHClient, changes: list[PackageChange], rollback: bool, deadline: float) -> int:
    return rpm_patch._run(client, _command(changes, rollback, False), deadline)[0]
