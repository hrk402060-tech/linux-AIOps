"""Linux 综合运维平台：运行安装向导，或使用 single / multi / status。"""
from __future__ import annotations

import argparse
from ipaddress import IPv4Address, IPv4Network
import json
from pathlib import Path, PurePosixPath
import subprocess
import sys

from install_media import export_payload, selected

DEFAULT = "platform"
LABELS = {"platform": "综合站", "management": "独立管理版"}
FIELDS = {
    "home": "安装目录", "bind": "监听地址", "port": "端口", "api-replicas": "API 副本数",
    "db-config": "数据库配置路径", "db-ca": "数据库 CA 证书路径",
    "config": "站点配置路径", "output": "清单输出目录",
}


class OptionsError(ValueError):
    """Invalid combination; do not echo parser errors containing untrusted arguments."""


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise OptionsError("参数不完整或不适用于所选模式。请使用 --help 查看用法。")


def defaults(edition: str, mode: str) -> dict[str, str]:
    if edition == "management" and mode == "multi":
        return {"config": "/opt/management-config/site.json", "output": "/opt/management-manifests"}
    platform = edition == DEFAULT
    fields = {"home": "/opt/ops-new" if platform else "/opt/management-local"}
    if mode != "status":
        fields.update(bind="127.0.0.1", port="18163" if platform else "18088")
        if not platform:
            fields["api-replicas"] = "2"
        elif mode == "multi":
            fields.update({"db-config": "/etc/ops/database.json", "db-ca": "/etc/ops/postgres-ca.pem"})
    return fields


def validate(values: dict[str, str], mode: str) -> None:
    paths: list[PurePosixPath] = []
    for key, value in values.items():
        if key == "bind":
            nets = ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
            try:
                valid = any(IPv4Address(value) in IPv4Network(n) for n in nets)
            except ValueError:
                valid = False
        elif key == "port":
            valid = value.isascii() and value.isdecimal() and len(value) <= 5 and 1024 <= int(value) <= 65535
        elif key == "api-replicas":
            valid = value in {"1", "2"}
        else:
            path = PurePosixPath(value)
            valid = (path.anchor == "/" and len(path.parts) > 1 and ".." not in path.parts
                     and value.isprintable() and not any(c in value for c in ',$"')
                     and (mode == "status" or not path.is_relative_to("/opt/linux-ops-platform"))
                     and all(not path.is_relative_to(p) and not p.is_relative_to(path) for p in paths))
            paths.append(path)
        if not valid:
            raise OptionsError(FIELDS[key] + "无效或路径重叠。")


def parse(argv: list[str]) -> tuple[str, str, dict[str, str], bool]:
    mode = argv[0] if argv else ""
    if mode not in ("single", "multi", "status"):
        raise OptionsError("请选择 single、multi 或 status。")
    flags = [v.partition("=")[0] for v in argv if v.startswith("--")]
    if len(set(flags)) != len(flags):
        raise OptionsError("参数不能重复。")
    parser = Parser(allow_abbrev=False, add_help=False)
    parser.add_argument("--edition", choices=LABELS, default=DEFAULT)
    edition = parser.parse_known_args(argv[1:])[0].edition
    fields = defaults(edition, mode)
    for key, default in fields.items():
        optional = key in {"bind", "port", "api-replicas"}
        parser.add_argument("--" + key, dest=key, required=not optional, default=default)
    if mode != "status":
        parser.add_argument("--check", action="store_true")
    values = vars(parser.parse_args(argv[1:]))
    values.pop("edition")
    check = values.pop("check", False)
    validate(values, mode)
    return edition, mode, values, check


def menu() -> tuple[str, str, dict[str, str], bool]:
    print("Linux 综合运维平台安装\n  1  单机安装（默认）\n  2  多机部署（外部 PostgreSQL 16）\n  3  独立管理版")
    answer = input("请选择 [1]：").strip() or "1"
    edition = DEFAULT
    if answer == "3":
        edition = "management"
        print("独立管理版\n  1  单机安装（默认）\n  2  生成多机清单（不直接部署）")
        answer = input("请选择 [1]：").strip() or "1"
    if answer not in {"1", "2"}:
        raise OptionsError("无效的部署方式。")
    mode = "single" if answer == "1" else "multi"
    values = {key: input(f"{FIELDS[key]} [{default}]：").strip() or default
              for key, default in defaults(edition, mode).items()}
    validate(values, mode)
    return edition, mode, values, False


def command(folder: Path, edition: str, mode: str, values: dict[str, str]) -> list[str]:
    script = f"{edition}_setup.py"
    if edition == "management" and mode == "status":
        script = "management_install.py"
    argv = [sys.executable, "-B", str(folder / "scripts" / script), mode]
    for key, value in values.items():
        argv.extend(["--" + key, value])
    return argv


def execute(argv: list[str]) -> int:
    return subprocess.run(argv, stdin=subprocess.DEVNULL, check=False).returncode


def confirm(edition: str, mode: str, values: dict[str, str]) -> bool:
    target = "单机安装" if mode == "single" else "多机部署（外部 PostgreSQL 16）"
    if edition == "management" and mode == "multi":
        target = "仅生成多机清单，不连接集群"
    print(f"离线预检通过。{LABELS[edition]} · {target}")
    for key, value in values.items():
        print(f"  {FIELDS[key]}：{value}")
    return input("输入 yes 确认执行，直接回车取消：").strip() == "yes"


def usage() -> None:
    print("""Linux 综合运维平台
  sh install.sh                     进入安装向导
  sh install.sh --verify            仅核对内置安装介质
  sh install.sh --extract /绝对新目录  导出离线向导、手册、工具和两套运行文件，不安装
以下参数可直接接在 sh install.sh 后：
  single --home 目录 [--bind 地址] [--port 端口] [--check]
  multi --home 目录 --db-config 文件 --db-ca 证书 [--bind 地址] [--port 端口] [--check]
  single --edition management --home 目录 [--bind 地址] [--port 端口] [--api-replicas 1|2] [--check]
  multi --edition management --config 文件 --output 目录 [--check]  仅生成多机清单
  status --home 目录 [--edition platform|management]
默认安装综合站。指定 --check 时仅离线预检，显式安装命令不再询问。详见 docs/unified-setup.md。""")


def main(argv: list[str]) -> int:
    if any(arg in {"-h", "--help"} for arg in argv):
        usage()
        return 0
    if not argv and not sys.stdin.isatty():
        usage()
        return 2
    try:
        if argv and argv[0] == "--extract":
            if len(argv) != 2 or not Path(argv[1]).is_absolute():
                raise OptionsError("用法：sh install.sh --extract /绝对新目录")
            target = Path(argv[1])
            count = export_payload(target)
            print(json.dumps({"status": "extracted", "directory": str(target), "files": count}, ensure_ascii=False))
            return 0
        edition, mode, values, check = parse(argv) if argv else menu()
        with selected(edition) as folder:
            cmd = command(folder, edition, mode, values)
            if not argv:
                result = execute([*cmd, "--check"])
                if result:
                    return result
                if not confirm(edition, mode, values):
                    print("已取消。")
                    return 0
            return execute([*cmd, "--check"] if check else cmd)
    except OptionsError as exc:
        print(exc, file=sys.stderr)
        return 2
    except (EOFError, KeyboardInterrupt):
        print("已中断，请核对现场状态后再操作。", file=sys.stderr)
        return 130
    except (ValueError, OSError):
        print("安装介质校验或启动失败，请核对包摘要、文件权限和可用空间。", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
