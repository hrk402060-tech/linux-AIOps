"""Docker boundaries for single-host PostgreSQL 16 recovery."""
from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import time
from typing import BinaryIO

from platform_layout import require, unique

PG = ("-h", "/var/run/postgresql", "-w", "-U", "platform", "-d", "platform")
PSQL = ("psql", *PG, "-XAtq", "-v", "ON_ERROR_STOP=1")
PROJECT = "com.docker.compose.project"
OWNER = "io.workposition.restore"
TICKET = "io.workposition.candidate"
DATA = "/var/lib/postgresql/data"


def docker(*args: str, query: str | None = None, src: BinaryIO | None = None,
           dest: BinaryIO | None = None, timeout: int = 90) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PG", "DOCKER_", "COMPOSE_"))}
    prefix = ["docker"]
    if os.name == "posix":
        prefix += ["--host", "unix:///var/run/docker.sock"]
    else:
        prefix += ["--host", "npipe:////./pipe/dockerDesktopLinuxEngine"]
    proc = subprocess.run([*prefix, *args], input=query.encode() if query else None, stdin=src,
                          stdout=dest or subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, timeout=timeout)
    if proc.returncode:
        raise RuntimeError(f"database {args[0]} failed ({proc.returncode})")
    return (proc.stdout or b"").decode().strip()


def sql(cid: str, query: str, *args: str) -> str:
    return docker("exec", "-i", cid, *PSQL, *args, query=query, timeout=1800)


def project_name(state: dict) -> str:
    project = state["project"]
    require(state["mode"] == "single" and re.fullmatch("ops[a-f0-9]{20}", project), "invalid single-host site")
    return project


def check_home(home: Path, state: dict) -> tuple[str, str]:
    project = project_name(state)
    require(home.is_absolute() and home.resolve() == home and home.is_dir(), "invalid installation")
    if os.name == "posix":
        require(home.stat().st_uid == 0 and not home.stat().st_mode & 0o077, "private installation required")
    for file in (home / "compose.json", home / "database.env"):
        require(file.is_file() and file.resolve() == file and file.stat().st_nlink == 1
                and file.stat().st_size < 65536, "invalid installation file")
        if os.name == "posix":
            require(file.stat().st_uid == 0 and not file.stat().st_mode & 0o077, "private file required")
    raw = (home / "compose.json").read_bytes()
    require(sha256(raw).hexdigest() == state["compose_sha256"], "changed compose file")
    cfg = json.loads(raw, object_pairs_hook=unique)
    pg = cfg["services"]["postgres"]
    volume = state.get("active_volume", project + "_database")
    mapping = {} if volume == project + "_database" else {"external": True, "name": volume}
    require(volume == project + "_database" or re.fullmatch(project + "_restore_[a-f0-9]{16,32}", volume),
            "unexpected active volume")
    require(cfg["name"] == project and cfg["volumes"]["database"] == mapping
            and pg["volumes"] == ["database:" + DATA] and pg["env_file"] == ["./database.env"]
            and re.fullmatch("sha256:[a-f0-9]{64}", pg["image"]), "unexpected database configuration")
    require(re.fullmatch(rb"POSTGRES_DB=platform\r?\nPOSTGRES_USER=platform\r?\n"
                         rb"POSTGRES_PASSWORD=(?:[0-9a-f]{64}|[A-Za-z0-9_-]{43})\r?\n?",
                         (home / "database.env").read_bytes()),
            "unexpected database settings")
    return pg["image"], volume


def verify_volume(project: str, volume: str, *, original: bool = False) -> None:
    if original:
        require(volume == project + "_database", "wrong source volume")
    else:
        require(re.fullmatch(project + "_restore_[0-9a-f]{16,32}", volume), "invalid candidate volume")
    info = json.loads(docker("volume", "inspect", "--format", "{{json .}}", volume))
    require(info["Driver"] == "local" and not info.get("Options") and info["Name"] == volume, "invalid volume driver")
    labels = info["Labels"] or {}
    if original:
        require(labels.get(PROJECT) == project and labels.get("com.docker.compose.volume") == "database",
                "invalid database volume labels")
    else:
        require(labels.get(OWNER) == project and labels.get(TICKET) == volume.rsplit("_", 1)[1],
                "invalid candidate volume labels")


def validate_candidate(state: dict, volume: str) -> None:
    project = project_name(state)
    require(volume != state.get("active_volume", project + "_database"), "volume is active")
    verify_volume(project, volume, original=volume == project + "_database")
    require(not docker("ps", "-aq", "--filter", "volume=" + volume), "volume already in use")


def container(cid: str) -> dict:
    require(re.fullmatch("[0-9a-f]{64}", cid), "invalid database container")
    spec = ('{"id":{{json .Id}},"running":{{json .State.Running}},"image":{{json .Image}},'
            '"labels":{{json .Config.Labels}},"mounts":{{json .Mounts}},"ports":{{json .HostConfig.PortBindings}},'
            '"mode":{{json .HostConfig.NetworkMode}},"networks":{{json .NetworkSettings.Networks}}}')
    info = json.loads(docker("container", "inspect", "--format", spec, cid))
    require(info["id"] == cid and info["running"] and not info["ports"] and len(info["mounts"]) == 1,
            "unexpected database container")
    mount = info["mounts"][0]
    require(mount["Type"] == "volume" and mount["Destination"] == DATA and mount["RW"], "invalid database mount")
    info["volume"] = mount["Name"]
    return info


def active(cid: str) -> tuple[str, str, str]:
    info = container(cid)
    labels = info["labels"] or {}
    project = labels.get(PROJECT, "")
    require(re.fullmatch("ops[a-f0-9]{20}", project) and labels.get("com.docker.compose.service") == "postgres",
            "invalid database service")
    volume = info["volume"]
    verify_volume(project, volume, original=volume == project + "_database")
    require(list(info["networks"]) == [project + "_private"], "invalid private network")
    net = info["networks"][project + "_private"]["NetworkID"]
    fmt = '{{.Internal}} {{index .Labels "com.docker.compose.project"}}'
    require(docker("network", "inspect", "--format", fmt, net) == "true " + project, "network not private")
    return project, info["image"], volume


def verify_source(home: Path, state: dict, cid: str) -> str:
    image, volume = check_home(home, state)
    require(active(cid) == (state["project"], image, volume), "source ownership mismatch")
    return image


def wait_db(cid: str, project: str, volume: str, image: str) -> None:
    info = container(cid)
    labels = info["labels"] or {}
    require(labels.get(OWNER) == project and labels.get(TICKET) == volume.rsplit("_", 1)[1]
            and info["mode"] == "none" and info["volume"] == volume and info["image"] == image,
            "invalid restore container")
    deadline = time.monotonic() + 60
    while True:
        try:
            docker("exec", cid, "pg_isready", "-h", "127.0.0.1", "-U", "platform")
            return
        except RuntimeError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(.3)


@contextmanager
def candidate(home: Path, state: dict, image: str) -> Iterator[tuple[str, str]]:
    project = project_name(state)
    ticket = secrets.token_hex(12)
    volume = project + "_restore_" + ticket
    labels = ["--label", OWNER + "=" + project, "--label", TICKET + "=" + ticket]
    require(not docker("volume", "ls", "-q", "--filter", "name=^" + volume + "$"), "candidate already exists")
    docker("volume", "create", *labels, volume)
    try:
        validate_candidate(state, volume)
        cid = docker("run", "--pull=never", "--network=none", "--restart=no", "-d", *labels,
                     "--env-file", str(home / "database.env"), "--mount",
                     f"type=volume,src={volume},dst={DATA}", image)
        try:
            wait_db(cid, project, volume, image)
            yield cid, volume
        finally:
            fmt = '{{.Id}} {{index .Config.Labels "io.workposition.candidate"}}'
            require(docker("inspect", "--format", fmt, cid) == f"{cid} {ticket}", "unexpected restore helper")
            docker("stop", "-t", "30", cid)
            docker("rm", cid)
        validate_candidate(state, volume)
    except BaseException:
        validate_candidate(state, volume)
        docker("volume", "rm", volume)
        raise
