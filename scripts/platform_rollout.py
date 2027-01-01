"""Switch a verified application or database while retaining a rollback record."""
from copy import deepcopy
import hashlib
import os
from pathlib import Path
import secrets

from platform_layout import require
import platform_migration as migration
import platform_requests as requests
import platform_setup as platform
import platform_site as site
import platform_snapshot as snapshot

JOURNAL = "maintenance-pending.json"
APP = ("frontend", "backend")


def version(root: Path) -> str:
    sha = hashlib.sha256()
    for name in ("backend", "frontend"):
        files = (root / name).rglob("*")
        for f in sorted(files):
            key = f.relative_to(root)
            if set(key.parts) & {"node_modules", "__pycache__", "dist", "tests", ".pytest_cache", ".venv"}:
                continue
            if f.name.startswith(".env") or f.suffix in {".pyc", ".tsbuildinfo"} or not f.is_file():
                continue
            require(f.resolve() == f, "source links are not permitted")
            sha.update(key.as_posix().encode() + b"\0" + platform.digest(f).encode())
    return sha.hexdigest()


def images(cfg: dict) -> dict:
    return {role: cfg["services"][role]["image"] for role in APP}


def compatible(state: dict, image: str, expected: str | None = None) -> str:
    head = platform.docker("run", "--rm", "--network", "none", "--pull", "never",
                           "--entrypoint", "alembic", image, "-c", "alembic.ini", "heads")
    require(head.strip() == "20261231_61 (head)", "migration requires an independent rollout")
    query = ("import psycopg\nwith psycopg.connect(options='-c statement_timeout=5000') as db:\n"
             " db.read_only=True\n"
             " rows=db.execute('SELECT version_num FROM public.alembic_version').fetchall()\n"
             " print(rows[0][0] if len(rows)==1 else 'unknown')")
    current = platform.docker("exec", site.containers(state)["backend"], "python", "-B", "-c", query)
    if current != migration.HEAD or expected is not None:
        migration.permit(state, current, expected)
    return current


def up(home: Path, state: dict, *roles: str) -> None:
    site.compose(home, state, "up", "-d", "--no-build", "--pull", "never", "--wait",
                 "--wait-timeout", "150", *roles)


def stop(home: Path, state: dict) -> None:
    site.compose(home, state, "stop", "--timeout", "60", *APP)


def set_config(home: Path, state: dict, cfg: dict) -> None:
    site.validate_layout(state, cfg)
    site.require_volumes(state, cfg)
    site.replace(home / "compose.json", cfg)
    state["compose_sha256"] = platform.digest(home / "compose.json")
    site.replace(home / "state.json", state)


def checkpoint(home: Path, state: dict, cfg: dict, action: str) -> None:
    require(not os.path.lexists(home / JOURNAL), "interrupted maintenance, run recover first")
    site.replace(home / JOURNAL, {"state": state, "compose": cfg, "action": action})


def completed(home: Path, state: dict) -> None:
    state["version"] = secrets.token_hex(16)
    site.replace(home / "state.json", state)
    requests.project(home, state)
    (home / JOURNAL).unlink()
    fd = os.open(home, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def authorize_database(cid: str, expected: str) -> None:
    require(snapshot.identity(cid, idle=True) == expected, "unexpected database system identity")
    snapshot.revoke_sessions(cid)


def recover(home: Path, project: str) -> dict:
    original = site.read(home / JOURNAL)
    state, cfg = original["state"], original["compose"]
    require(state["project"] == project == site.read(home / "state.json")["project"], "wrong recovery target")
    site.validate_layout(state, cfg)
    site.require_volumes(state, cfg)
    switch = original["action"] in ("switch", "revert", "migrate")
    if state["phase"] == "detached":
        site.compose(home, state, "down", "--timeout", "60")
    elif switch and not original.get("forward"):
        site.compose(home, state, "stop", "--timeout", "60")
        site.compose(home, state, "rm", "-f", "postgres")
    set_config(home, state, cfg)
    if state["phase"] != "detached":
        if switch and not original.get("forward"):
            up(home, state, "postgres")
            cid = site.containers(state)["postgres"]
            snapshot.verify_source(home, state, cid)
            if original["action"] == "migrate":
                require(migration.identity(cid, original["revision"]) == original["system_id"], "original changed")
            else:
                authorize_database(cid, original["system_id"])
        elif switch:
            up(home, state, "postgres")
            cid = site.containers(state)["postgres"]
            snapshot.verify_source(home, state, cid)
            require(snapshot.identity(cid, idle=False) == original["system_id"], "changed database identity")
        up(home, state)
        site.running(home, state, cfg)
    completed(home, state)
    requests.record(home, state, "recovered", operation=original["action"])
    return {"phase": state["phase"], "recovered": True}


def switch_db(home: Path, state: dict, cfg: dict, role: str) -> None:
    target = state[role]["volume"]
    desired = state[role]["system_id"]
    snapshot.validate_candidate(state, target)
    former = site.active_volume(state)
    old = snapshot.identity(site.containers(state)["postgres"], idle=False)
    action = "switch" if role == "candidate" else "revert"
    site.replace(home / JOURNAL, {"state": state, "compose": cfg, "action": action, "system_id": old})
    stop(home, state)
    site.compose(home, state, "stop", "--timeout", "60", "postgres")
    site.compose(home, state, "rm", "-f", "postgres")
    state["active_volume"] = target
    cfg["volumes"]["database"] = site.mapping(state, target)
    if role == "candidate":
        state["previous"] = {"id": secrets.token_hex(16), "volume": former, "system_id": old}
    else:
        state.setdefault("retained", []).append(former)
    state.pop(role)
    set_config(home, state, cfg)
    up(home, state, "postgres")
    cid = site.containers(state)["postgres"]
    snapshot.verify_source(home, state, cid)
    authorize_database(cid, desired)
    # Once a writer may see this database, recovery must keep it active.
    site.replace(home / JOURNAL, {"state": state, "compose": cfg, "action": action,
                                  "system_id": desired, "forward": True})
    up(home, state)
    site.running(home, state, cfg)


def application(home: Path, state: dict, cfg: dict, action: str, target: str | None,
                from_schema: str | None = None) -> dict:
    from source_install import ROOT, build_images

    previous = {"id": secrets.token_hex(16), "images": images(cfg), "release": state.get("release", "legacy"),
                "mounts": cfg["services"]["backend"]["volumes"]}
    proposed = deepcopy(cfg)
    if action == "upgrade":
        require(version(ROOT) == target and state.get("release") != target, "wrong or current release")
        build_images({key: proposed["services"][key] for key in APP})
        require(version(ROOT) == target, "source changed during build")
        release = target
    else:
        prior = state["rollback"]
        require(prior["id"] == target, "wrong previous release")
        for role in APP:
            proposed["services"][role]["image"] = prior["images"][role]
        proposed["services"]["backend"]["volumes"] = prior["mounts"]
        release = prior["release"]
    require(images(proposed) != images(cfg), "identical application images")
    backend = proposed["services"]["backend"]["image"]
    source = compatible(state, backend, from_schema)
    ddl = migration.plan(backend, source) if from_schema else None
    site.running(home, state, cfg)
    site.idle(state, cfg, source)
    checkpoint(home, state, cfg, action)
    stop(home, state)
    if ddl:
        return migration.activate(home, state, cfg, proposed, source, ddl, previous, release)
    if action == "upgrade":
        requests.mount(home, state, proposed)
    state.update(rollback=previous, release=release)
    set_config(home, state, proposed)
    up(home, state)
    site.running(home, state, proposed)
    return {"release": release, "rollback": previous["id"]}


def detach(home: Path, state: dict, cfg: dict) -> None:
    checkpoint(home, state, cfg, "uninstall")
    site.compose(home, state, "down", "--timeout", "60")
    require(not site.containers(state), "application still running")
    site.require_volumes(state, cfg)
    state["phase"] = "detached"


def reinstall(home: Path, state: dict, cfg: dict) -> None:
    require(state["phase"] == "detached" and not site.containers(state), "site is not detached")
    site.require_volumes(state, cfg)
    for svc in cfg["services"].values():
        require(platform.docker("image", "inspect", "--format", "{{.Id}}", svc["image"]) == svc["image"],
                "previously installed image missing")
    checkpoint(home, state, cfg, "reinstall")
    if state["mode"] == "single":
        up(home, state, "postgres")
        snapshot.revoke_sessions(site.containers(state)["postgres"])
    up(home, state)
    site.running(home, state, cfg)
    state["phase"] = "ready"
