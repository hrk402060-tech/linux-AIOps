"""Install the platform from a source checkout without an offline archive."""
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import platform_setup as platform  # noqa: E402


def build_images(services: platform.Data) -> None:
    for role, service in services.items():
        print(f"准备 {role} 镜像…", file=sys.stderr, flush=True)
        if role == "postgres":
            image = "postgres:16-alpine"
            platform.docker("pull", "--platform=linux/amd64", image, timeout=600)
        else:
            image = platform.docker("build", "--quiet", "--platform=linux/amd64",
                                    "-f", str(ROOT / role / "Dockerfile"), str(ROOT), timeout=1800)
            platform.require(re.fullmatch("sha256:[0-9a-f]{64}", image), "invalid build result")
        pin = platform.docker("image", "inspect", "--format", "{{.Id}}", image)
        platform.require(re.fullmatch("sha256:[0-9a-f]{64}", pin), "invalid image")
        service["image"] = pin


def menu() -> list[str]:
    print("综合站源码安装：1 单机（默认）  2 多机（外置 PostgreSQL 16）")
    print("新建 Kubernetes 主备站的数据库和共享卷：sh install.sh ha-infra --help")
    choice = input("部署方式 [1]：").strip() or "1"
    platform.require(choice in {"1", "2"}, "invalid mode")
    options = ["single" if choice == "1" else "multi"]
    fields = [("home", "安装目录", "/opt/ops-new"), ("bind", "监听地址", "127.0.0.1"),
              ("port", "端口", "18163")]
    if choice == "2":
        fields.extend([("db-config", "外置数据库配置", "/etc/ops/database.json"),
                       ("db-ca", "数据库 CA 证书", "/etc/ops/postgres-ca.pem")])
    else:
        fields.append(("backend-network", "后端网络：isolated 内部隔离 / egress 允许出站", "isolated"))
    for key, label, default in fields:
        options.extend(["--" + key, input(f"{label} [{default}]：").strip() or default])
    return options


def install(argv: list[str]) -> dict:
    if not argv and not sys.stdin.isatty():
        raise RuntimeError("请在终端运行或指定 single、multi、status；用 --help 查看用法。")
    args = platform.parse(argv or menu(), source=True)
    if args.mode == "status":
        platform.check_local()
        return platform.status(args.home, "source")
    platform.validate(args)
    platform.require(not args.home.is_relative_to(ROOT), "choose a new directory outside the repository")
    db, ca = platform.external(args)
    for name in ("backend/Dockerfile", "frontend/Dockerfile", "backend/requirements.txt",
                 "frontend/pnpm-lock.yaml", "backend/entrypoint.sh", "scripts/platform_preflight.py"):
        if not (ROOT / name).is_file():
            raise RuntimeError(f"缺少源码文件：{name}")
    if b"\r" in (ROOT / "backend/entrypoint.sh").read_bytes():
        raise RuntimeError("backend/entrypoint.sh 必须使用 Linux LF 换行。")
    if args.check:
        summary = {"mode": args.mode, "phase": "checked", "deployed": False, "revision": "source"}
        if args.mode == "single":
            summary["backend_network"] = args.backend_network
        return summary
    if not argv:
        print(f"{args.mode} · {args.home} · {args.bind}:{args.port}")
        if args.mode == "single":
            print(f"后端网络：{args.backend_network}，数据库仅限内部网络。")
        if input("将联网构建镜像并新装，输入 yes 继续，回车取消：").strip() != "yes":
            return {"phase": "cancelled"}
    platform.check_local()
    with socket.socket() as sock:
        sock.bind((args.bind, args.port))
    site = platform.build(args, db)
    build_images(site.compose["services"])
    return platform.start(args.home, site, db, ca, "source")


def main(argv: list[str]) -> int:
    import platform_maintenance as maintenance

    if argv and argv[0] == "ha-infra":
        import platform_ha_infra

        return platform_ha_infra.main(argv[1:])
    if argv and argv[0] in ("ha-render", "ha-check"):
        import platform_ha

        return platform_ha.main([argv[0].removeprefix("ha-"), *argv[1:]])
    if argv and argv[0] == "legacy-rehearse":
        import platform_legacy

        return platform_legacy.main(["rehearse", *argv[1:]])
    if argv and argv[0] in maintenance.OPS:
        return maintenance.main(argv)
    if argv in (["--help"], ["-h"]):
        print("维护命令：", " ".join(maintenance.OPS), "legacy-rehearse ha-render ha-check ha-infra",
              "\n使用 sh install.sh 命令 --help 查看参数。")
    try:
        result = install(argv)
    except (EOFError, KeyboardInterrupt):
        return 130
    except (KeyError, OSError, RuntimeError, TypeError, ValueError, subprocess.TimeoutExpired) as exc:
        reason = str(exc) if type(exc) is RuntimeError else type(exc).__name__
        print(f"源码安装失败：{reason}，请检查源码、目标目录与安装参数。", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    os.umask(0o077)
    sys.exit(main(sys.argv[1:]))
