"""Install the published platform on a new Linux host, with local or separate PostgreSQL."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import ssl
import subprocess
import sys
from urllib.request import ProxyHandler, build_opener

if __name__ == "__main__":
    sys.dont_write_bytecode = True

from platform_layout import Data, Site, build, database_config, require, unique, validate

ROOT = Path(__file__).resolve().parents[1]
ROLES = {"backend", "frontend", "postgres"}
REVISION = "cf889a576be9fa03001a4b012aa78740cdcbd2ef"


def parse(argv: list[str], *, source: bool = False) -> argparse.Namespace:
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    items = cli.add_subparsers(dest="mode", required=True)
    for mode in ("single", "multi", "status"):
        command = items.add_parser(mode, allow_abbrev=False)
        command.add_argument("--home", type=Path, required=True)
        if mode != "status":
            command.add_argument("--check", action="store_true")
            command.add_argument("--bind", default="127.0.0.1")
            command.add_argument("--port", type=int, default=18163)
        if source and mode == "single":
            command.add_argument("--backend-network", choices=("isolated", "egress"), default="isolated",
                                 help="Backend outbound network (default: isolated)")
        if mode == "multi":
            command.add_argument("--db-config", required=True, type=Path)
            command.add_argument("--db-ca", required=True, type=Path)
    flags = [v.partition("=")[0] for v in argv if v.startswith("--")]
    if len(flags) != len(set(flags)):
        cli.error("duplicate option")
    return cli.parse_args(argv)


def digest(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def verify_package(root: Path) -> Data:
    manifest = json.loads((root / "files.json").read_bytes(), object_pairs_hook=unique)
    expected = {"images.tar", "release.json", "scripts/platform_setup.py", "scripts/platform_layout.py",
                "scripts/platform_preflight.py", "docs/platform-setup.md", "setup.html"}
    require(isinstance(manifest, dict) and set(manifest) == expected, "unexpected file inventory")
    files = set()
    for path in root.rglob("*"):
        require(not path.is_symlink() and (path.is_dir() or path.is_file()), "unexpected entry")
        if path.is_file():
            files.add(path.relative_to(root).as_posix())
    require(files == expected | {"files.json"}, "missing or additional files")
    for name in expected:
        require(digest(root / name) == manifest[name], "damaged archive contents")
    pack = json.loads((root / "release.json").read_bytes(), object_pairs_hook=unique)
    require(pack["revision"] == REVISION and set(pack["images"]) == ROLES, "wrong platform release")
    for config in pack["images"].values():
        require(re.fullmatch("sha256:[0-9a-f]{64}", config), "wrong image identity")
    require(len(set(pack["images"].values())) == 3, "duplicate images")
    return pack


def docker(*args: str, timeout: int = 45) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("DOCKER_", "COMPOSE_", "PG"))}
    result = subprocess.run(["docker", "--host", "unix:///var/run/docker.sock", *args],
                            capture_output=True, timeout=timeout, env=env)
    if result.returncode:
        raise RuntimeError(f"docker {args[0]} failed ({result.returncode})")
    return result.stdout.decode("utf-8").strip()


def check_local() -> None:
    require(sys.platform == "linux" and os.geteuid() == 0, "Linux administrator required")
    require(os.environ.get("DOCKER_HOST", "unix:///var/run/docker.sock") == "unix:///var/run/docker.sock"
            and not os.environ.get("DOCKER_CONTEXT"), "local default Docker socket required")
    require(docker("version", "--format", "{{.Server.Os}}/{{.Server.Arch}}") == "linux/amd64",
            "Linux amd64 required")
    docker("compose", "version")


def external(args: argparse.Namespace) -> tuple[Data | None, bytes]:
    if args.mode == "single":
        return None, b""
    for f in (args.db_config, args.db_ca):
        require(f.is_absolute() and f.resolve() == f and not f.is_relative_to(ROOT) and f.is_file()
                and f.stat().st_nlink == 1 and 0 < f.stat().st_size < 65536, "unsafe configuration path")
    if os.name == "posix":
        meta = args.db_config.stat()
        require(meta.st_uid == os.geteuid() and not meta.st_mode & 0o077, "database config must be private")
    db = database_config(args.db_config.read_text(encoding="utf-8"))
    ca = args.db_ca.read_bytes()
    require(b"PRIVATE KEY" not in ca, "CA must be public")
    ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cadata=ca.decode("ascii"))
    return db, ca


def write(path: Path, content: bytes, public: bool = False) -> None:
    with path.open("xb") as f:
        os.fchmod(f.fileno(), 0o644 if public else 0o600)
        f.write(content)
        f.flush()
        os.fsync(f.fileno())


def persist(home: Path, info: Data) -> None:
    temp = home / ".status.tmp"
    write(temp, json.dumps(info, sort_keys=True).encode())
    temp.replace(home / "state.json")


def assign_images(site: Site, pack: Data) -> None:
    docker("image", "load", "-i", str(ROOT / "images.tar"), timeout=480)
    for role, service in site.compose["services"].items():
        image = pack["images"][role]
        actual = docker("image", "inspect", "--format", "{{.Id}} {{.Os}} {{.Architecture}}", image)
        require(actual == image + " linux amd64", "image identity mismatch")
        service["image"] = image


def prepare(home: Path, site: Site, ca: bytes, revision: str = REVISION) -> None:
    home.mkdir(mode=0o700)
    if revision == "source":
        import platform_requests
        import platform_rollout

        site.summary["release"] = platform_rollout.version(ROOT)
        platform_requests.mount(home, site.summary, site.compose)
    write(home / "backend.env", site.backend_env.encode())
    write(home / "initial-login.txt", (site.login + "\n").encode())
    if ca:
        write(home / "site-ca.pem", ca, public=True)
    else:
        write(home / "database.env", site.database_env.encode())
    write(home / "compose.json", json.dumps(site.compose, indent=2).encode())
    site.summary.update(revision=revision, compose_sha256=digest(home / "compose.json"))
    persist(home, site.summary)


def probe_database(home: Path, db: Data, image: str) -> None:
    tool = ROOT / "scripts/platform_preflight.py"
    network = db.get("lab_link", "bridge")
    if network != "bridge":
        label = '{{.Name}} {{.Internal}} {{index .Labels "io.workposition.db-lab"}}'
        require(docker("network", "inspect", "--format", label, network) == f"{network} true {network}",
                "unexpected lab network")
    result = docker("run", "--rm", "--network", network, "--read-only", "--pull", "never",
                    "--env-file", str(home / "backend.env"), "--cap-drop", "ALL",
                    "--mount", f"type=bind,source={tool},target=/tmp/check.py,readonly",
                    "--mount", f"type=bind,source={home / 'site-ca.pem'},target=/opt/site-ca.pem,readonly",
                    "--entrypoint", "python", image, "-B", "/tmp/check.py", str(db["database_oid"]))
    require(result == "checked", "external database refused")


def status(home: Path, revision: str = REVISION) -> Data:
    require(home.is_absolute() and home.resolve() == home and home.is_dir()
            and home.stat().st_uid == 0 and not home.stat().st_mode & 0o077, "invalid installation root")
    state = json.loads((home / "state.json").read_bytes(), object_pairs_hook=unique)
    project = state["project"]
    require(re.fullmatch("ops[a-f0-9]{20}", project) and state["revision"] == revision
            and digest(home / "compose.json") == state["compose_sha256"], "invalid installation")
    expected = json.loads((home / "compose.json").read_bytes())
    require(expected["name"] == project and state["mode"] in {"single", "multi"}, "wrong installation")
    roles = ROLES if state["mode"] == "single" else ROLES - {"postgres"}
    observed = {}
    for role in sorted(roles):
        ids = docker("ps", "-aq", "--filter", "label=com.docker.compose.project=" + project,
                     "--filter", "label=com.docker.compose.service=" + role).splitlines()
        require(len(ids) == 1, "missing or ambiguous service")
        detail = docker("inspect", "--format", "{{.Image}} {{.State.Health.Status}}", ids[0])
        require(detail == expected["services"][role]["image"] + " healthy", "service unhealthy or changed")
        observed[role] = "healthy"
    origin = state["origin"]
    require(re.fullmatch(r"http://[0-9.]+:[0-9]+", origin), "invalid origin")
    with build_opener(ProxyHandler({})).open(origin + "/api/health", timeout=6) as response:
        require(response.status == 200 and json.load(response)["status"] == "ok", "HTTP health failed")
    result = {"project": project, "mode": state["mode"], "origin": origin, "revision": revision,
              "phase": "ready", "services": observed, "lab": state.get("lab", False)}
    if revision == "source" and state["mode"] == "single":
        import platform_network
        import platform_site

        platform_site.validate_layout(state, expected)
        platform_network.verify_runtime(state, expected, platform_site.containers(state))
        result["backend_network"] = state.get("backend_network", "isolated")
    return result


def install(args: argparse.Namespace) -> Data:
    validate(args)
    require(not args.home.is_relative_to(ROOT), "choose a directory outside the package")
    db, ca = external(args)
    pack = verify_package(ROOT)
    if args.check:
        return {"mode": args.mode, "phase": "checked", "revision": REVISION, "deployed": False}
    check_local()
    with socket.socket() as sock:
        sock.bind((args.bind, args.port))
    site = build(args, db)
    assign_images(site, pack)
    return start(args.home, site, db, ca, REVISION)


def start(home: Path, site: Site, db: Data | None, ca: bytes, revision: str) -> Data:
    if db is not None and revision == "source":
        site.summary["database_oid"] = db["database_oid"]
    prepare(home, site, ca, revision)
    stage = "database"
    try:
        if db is not None:
            probe_database(home, db, site.compose["services"]["backend"]["image"])
        stage = "startup"
        docker("compose", "--env-file", "/dev/null", "-p", site.name, "-f", str(home / "compose.json"),
               "up", "-d", "--no-build", "--pull", "never", "--wait", "--wait-timeout", "180", timeout=220)
        stage = "health"
        result = status(home, revision)
    except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as exc:
        persist(home, {**site.summary, "phase": "failed", "stage": stage})
        raise RuntimeError(f"{stage} failed, review private installation state") from exc
    persist(home, {**site.summary, "phase": "ready"})
    if revision == "source":
        import platform_requests

        platform_requests.project(home, {**site.summary, "phase": "ready"})
    return result


def main(argv: list[str]) -> int:
    args = parse(argv)
    try:
        if args.mode == "status":
            check_local()
            result = status(args.home)
        else:
            result = install(args)
    except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired, KeyError, TypeError, RecursionError) as exc:
        reason = str(exc) if type(exc) is RuntimeError else type(exc).__name__
        print(f"Platform {args.mode} failed ({reason}). See docs/platform-setup.md.", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    os.umask(0o077)
    sys.exit(main(sys.argv[1:]))
