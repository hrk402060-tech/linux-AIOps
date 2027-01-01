"""Ownership, idle and integrity checks for source-installed Compose sites."""
from contextlib import contextmanager
from collections.abc import Iterator
import json
import os
from pathlib import Path
import re
import secrets
import stat

from platform_layout import backend_networks, require, unique
import platform_setup as platform

VIEW = "./maintenance/view:/run/ops-maintenance/view:ro"
INBOX = "./maintenance/inbox:/run/ops-maintenance/inbox"
STORAGE = "storage:/var/lib/linux-ops"
IMAGE = r"sha256:[a-f0-9]{64}"


def private(path: Path) -> None:
    info = path.lstat()
    require(path.is_absolute() and path.resolve() == path and info.st_uid == 0 and not info.st_mode & 0o077
            and (stat.S_ISDIR(info.st_mode) or (stat.S_ISREG(info.st_mode) and info.st_nlink == 1)),
            "private root-owned path required")


def read(path: Path) -> dict:
    private(path)
    require(path.is_file() and path.stat().st_size <= 1024**2, "invalid site record")
    data = json.loads(path.read_bytes(), object_pairs_hook=unique)
    require(isinstance(data, dict), "expected a site record")
    return data


def replace(path: Path, data: dict, public: bool = False) -> None:
    tmp = path.with_name("." + path.name + "-" + secrets.token_hex(10))
    platform.write(tmp, json.dumps(data, sort_keys=True, indent=2).encode(), public)
    tmp.replace(path)
    fd = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def locked(directory: Path) -> Iterator[None]:
    import fcntl

    fd = os.open(directory, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def validate_layout(state: dict, config: dict) -> None:
    project = state["project"]
    require(re.fullmatch("ops[a-f0-9]{20}", project) and config["name"] == project
            and state["revision"] == "source" and state["mode"] in {"single", "multi"}, "wrong site")
    services = config["services"]
    roles = {"frontend", "backend"}
    if state["mode"] == "single":
        roles.add("postgres")
    require(set(services) == roles and all(re.fullmatch(IMAGE, v["image"]) for v in services.values()),
            "unexpected application layout")
    require(set(config["volumes"]) == ({"storage", "database"} if "postgres" in roles else {"storage"})
            and config["volumes"]["storage"] == {}, "unexpected storage")
    api = services["backend"]
    mounts = ([STORAGE], [STORAGE, VIEW, INBOX]) if state["mode"] == "single" else (
        [STORAGE, "./site-ca.pem:/opt/site-ca.pem:ro"],)
    require(api["volumes"] in mounts and api["env_file"] == ["./backend.env"]
            and not services["frontend"].get("volumes"), "unexpected application mount")
    require(services["frontend"]["ports"] == [state["origin"].removeprefix("http://") + ":80"],
            "unexpected public binding")
    if "postgres" in roles:
        pg = services["postgres"]
        require(pg["volumes"] == ["database:/var/lib/postgresql/data"] and pg["env_file"] == ["./database.env"]
                and config["networks"] == {"private": {"internal": True}, "web": {}}
                and pg["networks"] == ["private"] and not pg.get("ports") and not api.get("ports")
                and api["networks"] == backend_networks(state.get("backend_network", "isolated"))
                and services["frontend"]["networks"] == ["private", "web"]
                and all(not (set(v) & {"privileged", "network_mode", "cap_add", "external_links"})
                        for v in services.values()), "unexpected service network")
        volume = state.get("active_volume", project + "_database")
        require(config["volumes"]["database"] == mapping(state, volume), "wrong database mapping")


def mapping(state: dict, volume: str) -> dict:
    name = state["project"]
    if volume == name + "_database":
        return {}
    require(re.fullmatch(name + "_restore_[0-9a-f]{24}", volume), "foreign database volume")
    return {"name": volume, "external": True}


def active_volume(state: dict) -> str:
    return state.get("active_volume", state["project"] + "_database")


def load(home: Path) -> tuple[dict, dict]:
    private(home)
    state = read(home / "state.json")
    config = read(home / "compose.json")
    require(platform.digest(home / "compose.json") == state["compose_sha256"], "changed compose file")
    validate_layout(state, config)
    for file in ("backend.env", "database.env") if state["mode"] == "single" else ("backend.env",):
        private(home / file)
    return state, config


def compose(home: Path, state: dict, *args: str) -> str:
    return platform.docker("compose", "--env-file", "/dev/null", "-p", state["project"],
                           "-f", str(home / "compose.json"), *args, timeout=240)


def containers(state: dict) -> dict[str, str]:
    output = platform.docker("ps", "-a", "--no-trunc", "--filter",
                             "label=com.docker.compose.project=" + state["project"], "--format",
                             '{{.ID}} {{.Label "com.docker.compose.service"}}')
    result = {}
    for row in output.splitlines():
        cid, role = row.split()
        require(re.fullmatch("[a-f0-9]{64}", cid) and role not in result, "ambiguous service identity")
        result[role] = cid
    return result


def require_volumes(state: dict, config: dict) -> None:
    project = state["project"]
    for role in config["volumes"]:
        volume = project + "_" + role
        if role == "database":
            volume = state.get("active_volume", volume)
        info = json.loads(platform.docker("volume", "inspect", "--format", "{{json .}}", volume))
        require(info["Name"] == volume and info["Driver"] == "local" and not info.get("Options"),
                "expected an existing local data volume")
        labels = info["Labels"] or {}
        if volume == project + "_" + role:
            require(labels.get("com.docker.compose.project") == project
                    and labels.get("com.docker.compose.volume") == role, "unexpected volume owner")
        else:
            require(mapping(state, volume) and labels.get("io.workposition.restore") == project
                    and labels.get("io.workposition.candidate") == volume.split("_")[-1], "unexpected restore volume")


def running(home: Path, state: dict, config: dict) -> dict[str, str]:
    require_volumes(state, config)
    ids = containers(state)
    require(set(ids) == set(config["services"]), "unexpected containers")
    platform.status(home, "source")
    for role in ("postgres", "backend"):
        if role not in ids:
            continue
        mounts = json.loads(platform.docker("inspect", "--format", "{{json .Mounts}}", ids[role]))
        expected = state.get("active_volume", state["project"] + "_database") if role == "postgres" \
            else state["project"] + "_storage"
        require([m["Name"] for m in mounts if m["Type"] == "volume"] == [expected], "unexpected runtime volume")
    return ids


IDLE_SQL = """SELECT (SELECT count(*) FROM terminal_sessions WHERE ended_at IS NULL)
 + (SELECT count(*) FROM diagnostic_jobs WHERE finished_at IS NULL)
 + (SELECT count(*) FROM knowledge_sync_rounds WHERE finished_at IS NULL)
 + (SELECT count(*) FROM knowledge_sync_runs WHERE finished_at IS NULL)
 + (SELECT count(*) FROM platform_data_jobs WHERE status IN ('queued','running'))
 + (SELECT count(*) FROM kubernetes_operations WHERE status IN ('running','executing','unknown'))
 + (SELECT count(*) FROM scan_tasks WHERE started_at IS NOT NULL AND finished_at IS NULL)
 + (SELECT count(*) FROM knowledge_backfill_jobs WHERE started_at IS NOT NULL AND finished_at IS NULL)
 + (SELECT count(*) FROM kubernetes_collection_runs WHERE started_at IS NOT NULL AND finished_at IS NULL)
 + (SELECT count(*) FROM alert_notifications WHERE status IN ('sending','running'))"""


def idle(state: dict, config: dict, revision: str = "20261231_61") -> None:
    backend = containers(state).get("backend")
    require(backend and "backend" in config["services"], "backend missing")
    program = ("import psycopg,sys\nwith psycopg.connect(options='-c statement_timeout=5000') as c:\n"
               " c.read_only=True\n"
               " print(c.execute(sys.argv[1]).fetchone()[0])\n")
    from platform_migration import HEAD, TABLES, path
    missing = {TABLES[k] for k in path(revision, HEAD)}
    check = "\n".join(line for line in IDLE_SQL.splitlines() if not any(f"FROM {k} " in line for k in missing))
    count = platform.docker("exec", backend, "python", "-B", "-c", program, check)
    require(count == "0", "active tasks or sessions; defer maintenance")
