"""Install or maintain an isolated management instance from an offline bundle."""
from __future__ import annotations

import argparse
import base64
import hashlib
from ipaddress import IPv4Address
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import stat
import subprocess
import sys

from management_runtime import (
    State, docker, labels, prefix, provision_db, start_replicas, start_web,
    validate_db, verify_container, wait_web,
)

BUNDLE = Path(__file__).resolve().parents[1]


def new_home(home: Path) -> None:
    if not home.is_absolute() or home.resolve() != home or home.exists() or "," in str(home):
        raise ValueError("an unused, absolute installation directory is required")
    if not home.parent.is_dir():
        raise ValueError("parent directory does not exist")
    home.mkdir(mode=0o700)


def origin(bind: str, port: int) -> str:
    ip = IPv4Address(bind)
    if ip.is_unspecified or ip.is_multicast or not 1024 <= port <= 65535:
        raise ValueError("specify a single local IPv4 address and port 1024-65535")
    return f"http://{ip}:{port}"


def verify_files(root: Path) -> None:
    contents = set()
    for item in root.rglob("*"):
        if item.is_symlink() or not (item.is_dir() or item.is_file()):
            raise ValueError("unexpected file type in bundle")
        if item.is_file():
            contents.add(item.relative_to(root).as_posix())
    manifest = json.loads((root / "files.json").read_bytes())
    if not isinstance(manifest, dict) or not manifest or set(manifest) != contents - {"files.json"}:
        raise ValueError("bundle contents differ from manifest")
    for name, expected in manifest.items():
        path = root / name
        if not path.is_relative_to(root) or path.resolve() != path or not path.is_file():
            raise ValueError(f"invalid file: {name}")
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                raise ValueError(f"file digest mismatch: {name}")


def write(path: Path, data: str, public: bool = False) -> None:
    tmp = path.with_name("." + path.name + "-" + secrets.token_hex(6))
    try:
        with tmp.open("x", encoding="utf8") as file:
            os.fchmod(file.fileno(), 0o644 if public else 0o600)
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(tmp, path)
        descriptor = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    finally:
        tmp.unlink(missing_ok=True)


def persist(home: Path, state: State) -> None:
    write(home / "state.json", json.dumps(state, indent=2))


def gateway(home: Path, slot: str, state: State) -> None:
    template = "gateway-pair.template" if state.get("replicas", 1) == 2 else "gateway.template"
    text = (home / template).read_text(encoding="utf8")
    write(home / "gateway/site.conf", text.replace("__API__", f"{prefix(state)}-api-{slot}"), True)


def images() -> dict[str, str]:
    mapping = json.loads((BUNDLE / "images.json").read_bytes())
    if set(mapping) != {"api", "db", "web"}:
        raise ValueError("missing images")
    if not all(value in docker("image", "ls", "--no-trunc", "-q").splitlines() for value in mapping.values()):
        docker("image", "load", "-i", str(BUNDLE/"images.tar"), timeout=600)
    for value in mapping.values():
        actual = docker("image", "inspect", "--format", "{{.Id}} {{.Os}} {{.Architecture}}", value)
        if actual != value + " linux amd64":
            raise ValueError("wrong offline image")
    return mapping


def install_files(home: Path) -> None:
    names = json.loads((BUNDLE / "files.json").read_bytes())
    for name in names:
        if name.split("/")[0] not in {"app", "sdk", "web", "scripts", "gateway.template", "gateway-pair.template"}:
            continue
        dst = home / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(BUNDLE / name, dst)
        dst.chmod(0o644)
    (home / "gateway").mkdir()
    for folder in ("app", "sdk", "web", "gateway"):
        (home / folder).chmod(0o755)
        for path in (home / folder).rglob("*"):
            if path.is_dir():
                path.chmod(0o755)


def prepare_network(state: State) -> None:
    name = prefix(state)
    docker("network", "create", "--internal", *labels(state, "private"), name)
    docker("network", "create", *labels(state, "gateway"), name + "-web")
    volume = name + "-storage"
    docker("volume", "create", *labels(state, "storage"), volume)
    docker("run", "--rm", "--pull", "never", "--network", "none", "--mount",
           f"type=volume,source={volume},target=/data", state["images"]["api"],
           "python", "-c", "import os; os.chown('/data',10001,10001); os.chmod('/data',0o700)")


def cleanup_owned(state: State, allow_data: bool) -> None:
    selector = "label=io.workposition.install=" + state["id"]
    containers = docker("ps", "-aq", "--no-trunc", "--filter", selector).splitlines()
    for cid in containers:
        attrs = json.loads(docker("inspect", "--format", "{{json .Config.Labels}}", cid))
        role = attrs["io.workposition.role"]
        if role not in {"api", "database", "web"}:
            raise ValueError("unrecognized role")
        verify_container(state, cid, role)
        docker("stop", "-t", "15", cid)
        docker("rm", cid)
    for kind in ["network", "volume"] if allow_data else ["network"]:
        names = docker(kind, "ls", "--format", "{{.Name}}", "--filter", selector).splitlines()
        for name in names:
            if not (name == prefix(state) or name.startswith(prefix(state) + "-")):
                raise ValueError("unexpected resource name")
            current = docker(kind, "inspect", "--format", '{{index .Labels "io.workposition.install"}}', name)
            if current != state["id"]:
                raise ValueError("unexpected resource label")
            docker(kind, "rm", name)


def install(home: Path, bind: str, port: int, replicas: int = 1) -> State:
    address = origin(bind, port)
    if replicas not in (1, 2):
        raise ValueError("invalid API replica count")
    if home.exists():
        raise ValueError("installation path already exists; no changes made")
    with socket.socket() as probe:
        probe.bind((bind, port))
    verify_files(BUNDLE)
    state: State = {"id": secrets.token_hex(16), "bind": bind, "port": port, "origin": address,
                    "images": images(), "active": "a", "slots": {}, "phase": "initializing", "replicas": replicas}
    new_home(home)
    initial = secrets.token_urlsafe(22) + "Ab1!"
    secret = {"db": secrets.token_hex(32),
              "master": base64.b64encode(secrets.token_bytes(32)).decode()}
    persist(home, state)
    try:
        install_files(home)
        write(home / "private.json", json.dumps(secret))
        write(home / "initial-login.txt", initial + "\n")
        prepare_network(state)
        db = provision_db(state, "a", secret, (BUNDLE/"empty.dump").read_bytes())
        validate_db(state, db)
        state["slots"]["a"] = {"db": db}
        start_replicas(home, state, "a", secret, state["slots"]["a"], first=initial)
        gateway(home, "a", state)
        state["web"] = start_web(home, state)
        wait_web(state)
        state["phase"] = "ready"
        persist(home, state)
        return state
    except BaseException:
        state["phase"] = "failed"
        persist(home, state)
        cleanup_owned(state, allow_data=True)
        raise


def read(home: Path) -> State:
    if home.resolve() != home or not home.is_dir() or home.stat().st_uid != os.geteuid():
        raise ValueError("untrusted installation path")
    if stat.S_IMODE(home.stat().st_mode) & 0o077:
        raise ValueError("private installation directory required")
    data = json.loads((home / "state.json").read_bytes())
    prefix(data)
    return data


def main() -> None:
    import fcntl
    from management_recovery import maintain

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["install", "status", "backup", "restore", "activate", "rollback", "recover"])
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18088)
    parser.add_argument("--api-replicas", type=int, choices=(1, 2), default=1)
    parser.add_argument("--directory", type=Path)
    parser.add_argument("--manifest-sha256")
    parser.add_argument("--confirm")
    args = parser.parse_args()
    os.umask(0o077)
    if os.geteuid() != 0 or not docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}").startswith("unix:///"):
        raise RuntimeError("run on a local Linux Docker host as its administrator")
    if os.environ.get("DOCKER_HOST") and not os.environ["DOCKER_HOST"].startswith("unix:///"):
        raise RuntimeError("a local Docker socket is required")
    if args.action == "install":
        state = install(args.home, args.bind, args.port, args.api_replicas)
    else:
        descriptor = os.open(args.home, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            state = read(args.home)
            maintain(args, state, persist, gateway)
        finally:
            os.close(descriptor)
    print(json.dumps({k: state.get(k) for k in (
        "id", "origin", "phase", "replicas", "active", "pending", "previous", "last_backup",
    )}))


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as failure:
        sys.exit(str(failure) if isinstance(failure, (RuntimeError, ValueError)) else type(failure).__name__)
