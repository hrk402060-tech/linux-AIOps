import re
import shlex
import time

import paramiko

from src.models.vulnerability import VulnerabilityFinding
from src.services.rpm_patch import PackageChange, PatchUpdateError, _run

_NAME = re.compile(r"[a-z0-9][a-z0-9.+-]{0,158}[a-z0-9]")
_VERSION = re.compile(r"(?:(?:0|[1-9][0-9]{0,9}):)?[0-9][A-Za-z0-9.+~-]{0,238}")
_ARCH = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
_FORMAT = r"${Package}\t${Version}\t${Architecture}\t${Status}\n"


def _valid(name: str, current: str, target: str) -> bool:
    return bool(
        _NAME.fullmatch(name) and _VERSION.fullmatch(current) and _VERSION.fullmatch(target)
        and current != target
    )


def is_apt_advice(finding: VulnerabilityFinding) -> bool:
    return bool(
        finding.conclusion == "confirmed" and finding.confidence == "high" and finding.knowledge_version
        and _valid(finding.package_name, finding.installed_version, finding.fixed_version)
    )


def update_package(client: paramiko.SSHClient, name: str, current: str, target: str) -> PackageChange:
    return _change(client, name, current, target)


def rollback_package(client: paramiko.SSHClient, applied: PackageChange) -> PackageChange:
    return _change(client, applied.name, applied.after, applied.before, applied)


def _change(
    client: paramiko.SSHClient, name: str, current: str, target: str, applied: PackageChange | None = None,
) -> PackageChange:
    if not _valid(name, current, target):
        raise PatchUpdateError("缺少可核对的 Debian 二进制软件包或版本")
    deadline = time.monotonic() + 85
    version, arch = _installed(client, name, deadline)
    if version != current or (applied and (arch != applied.arch or applied.manager != "apt")):
        raise PatchUpdateError("当前版本或架构与记录不符，请先核对软件包并复扫")
    before, fixed = (target, current) if applied else (current, target)
    compare = shlex.join(["dpkg", "--compare-versions", before, "lt", fixed])
    if _run(client, compare, deadline)[0] != 0:
        raise PatchUpdateError("dpkg 未确认修复版本高于原版本，已阻止变更")
    change = PackageChange(name, current, target, arch, "apt")
    _require_candidate(client, change, deadline)
    args = _arguments(change, rollback=applied is not None)
    code, plan = _run(client, shlex.join(["apt-get", "--simulate", *args]), deadline)
    if code != 0 or not _single_change(plan, change):
        raise PatchUpdateError("APT 模拟未确认仅变更指定软件包，请人工核对依赖和仓库")
    invocation = shlex.join(["flock", "-n", "/run/lock/linux-aiops-patch.lock", "apt-get", "-y", *args])
    command = f'if [ "$(id -u)" = 0 ]; then exec {invocation}; else exec sudo -n -- {invocation}; fi'
    try:
        code, _ = _run(client, command, deadline)
        if code != 0 or _installed(client, name, deadline) != (target, arch):
            raise PatchUpdateError("目标版本未核实")
    except (EOFError, OSError, paramiko.SSHException, PatchUpdateError) as error:
        raise PatchUpdateError("APT 变更结果未确认，请检查软件包事务并复扫", verify_required=True) from error
    return change


def _installed(client: paramiko.SSHClient, name: str, deadline: float) -> tuple[str, str]:
    command = shlex.join(["dpkg-query", "-W", f"-f={_FORMAT}", "--", f"{name}:*"])
    code, output = _run(client, command, deadline)
    rows = output.splitlines()
    fields = rows[0].split("\t") if len(rows) == 1 else []
    if (
        code or len(fields) != 4 or fields[0] != name or not _VERSION.fullmatch(fields[1])
        or not _ARCH.fullmatch(fields[2]) or fields[3] != "install ok installed"
    ):
        raise PatchUpdateError("未确认唯一、完整且未被保留的已安装二进制包")
    return fields[1], fields[2]


def _require_candidate(client: paramiko.SSHClient, change: PackageChange, deadline: float) -> None:
    spec = f"{change.name}:{change.arch}"
    code, output = _run(client, shlex.join(["apt-cache", "madison", spec]), deadline)
    for line in output.splitlines():
        fields = [item.strip() for item in line.split("|")]
        if (
            not code and len(fields) == 3 and fields[0] in {change.name, spec}
            and fields[1] == change.after and fields[2].endswith(" Packages")
        ):
            return
    raise PatchUpdateError("APT 已启用仓库中没有完全匹配的二进制版本，未开始变更")


def _arguments(change: PackageChange, *, rollback: bool, extra: tuple[PackageChange, ...] = ()) -> list[str]:
    return [
        "--only-upgrade", "--no-remove", "--no-install-recommends",
        "-o", "APT::Get::AllowUnauthenticated=false", "-o", "Acquire::AllowInsecureRepositories=false",
        "-o", "APT::Get::allow-change-held-packages=false",
        *(["--allow-downgrades"] if rollback else ["-o", "APT::Get::allow-downgrades=false"]),
        "install", "--", *(f"{row.name}:{row.arch}={row.after}" for row in (change, *extra)),
    ]


def _single_change(plan: str, change: PackageChange) -> bool:
    actions = [line.strip() for line in plan.splitlines() if re.match(r"^\s*(Inst|Conf|Remv|Purg)\b", line)]
    if len(actions) != 2:
        return False
    name, arch = re.escape(change.name), re.escape(change.arch)
    package = rf"{name}(?::{arch})?"
    candidate = rf"\({re.escape(change.after)} [^()]*\[{arch}\]\)"
    return bool(
        re.fullmatch(rf"Inst {package} \[{re.escape(change.before)}\] {candidate}", actions[0])
        and re.fullmatch(rf"Conf {package} {candidate}", actions[1])
    )
