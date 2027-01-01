"""Generate a fresh, isolated Compose project from the approved platform images."""
import argparse
import base64
from dataclasses import dataclass, field
from ipaddress import IPv4Address, IPv4Network
import json
import os
from pathlib import Path
import re
import secrets
from typing import Any

Data = dict[str, Any]
RESERVED = Path("/opt/linux-ops-platform")
IDENT = r"[a-z][a-z0-9_]{2,47}"
DNS = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"


@dataclass
class Site:
    name: str
    summary: Data
    compose: Data
    backend_env: str = field(repr=False)
    database_env: str = field(repr=False)
    login: str = field(repr=False)


def require(ok: object, reason: str) -> None:
    if not ok:
        raise ValueError(reason)


def validate(args: argparse.Namespace) -> None:
    home = args.home
    require(home.is_absolute() and not home.is_relative_to(RESERVED) and home.parent.is_dir()
            and not os.path.lexists(home) and home.resolve() == home and not any(c in str(home) for c in "$,\n\r"),
            "an unused absolute installation directory outside the existing platform is required")
    ip = IPv4Address(args.bind)
    allowed = ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
    require(any(ip in IPv4Network(block) for block in allowed) and 1024 <= args.port <= 65535,
            "invalid private address or port")


def unique(pairs: list[tuple[str, object]]) -> Data:
    require(len(pairs) == len(dict(pairs)), "duplicate configuration field")
    return dict(pairs)


def database_config(raw: str) -> Data:
    db = json.loads(raw, object_pairs_hook=unique)
    require(isinstance(db, dict) and set(db) - {"lab_link"} ==
            {"host", "port", "database", "user", "password", "database_oid"},
            "unexpected database configuration")
    if "lab_link" in db:
        require(isinstance(db["lab_link"], str) and re.fullmatch("ops-lab-[a-f0-9]{16}", db["lab_link"]),
                "invalid isolated database link")
    host = db["host"]
    require(isinstance(host, str) and len(host) <= 253 and "." in host and not host.endswith(".localhost")
            and all(re.fullmatch(DNS, part) for part in host.split(".")) and not host.split(".")[-1].isdigit(),
            "expected a fully qualified database DNS name")
    for key in ("database", "user"):
        val = db[key]
        require(isinstance(val, str) and re.fullmatch(IDENT, val) and not val.startswith("pg_")
                and val not in {"postgres", "sentinel", "template0", "template1", "management"},
                "requires a dedicated new database and role")
    require(type(db["port"]) is int and 1 <= db["port"] <= 65535
            and type(db["database_oid"]) is int and 16384 <= db["database_oid"] < 2**32,
            "invalid database port or OID")
    require(isinstance(db["password"], str) and re.fullmatch(r"[a-zA-Z0-9._@!+=/-]{20,128}", db["password"]),
            "invalid database password format")
    return db


def connection(db: Data | None, password: str) -> dict[str, str]:
    if db is None:
        return {"PGHOST": "postgres", "PGUSER": "platform", "PGPASSWORD": password, "PGDATABASE": "platform"}
    return {"PGHOST": db["host"], "PGUSER": db["user"], "PGPASSWORD": db["password"],
            "PGPORT": str(db["port"]), "PGDATABASE": db["database"], "PGSSLMODE": "verify-full",
            "PGSSLROOTCERT": "/opt/site-ca.pem"}


def service(image: str, check: list[str]) -> Data:
    return {"image": image, "restart": "unless-stopped", "pull_policy": "never",
            "healthcheck": {"test": ["CMD", *check], "interval": "5s", "timeout": "4s",
                            "retries": 12, "start_period": "20s"}}


def backend_networks(mode: str) -> list[str]:
    require(mode in ("isolated", "egress"), "invalid backend network")
    return ["private", "web"] if mode == "egress" else ["private"]


def build(args: argparse.Namespace, db: Data | None) -> Site:
    require((args.mode, db is None) in {("single", True), ("multi", False)}, "topology mismatch")
    project = "ops" + secrets.token_hex(10)
    password, first = secrets.token_urlsafe(32), secrets.token_hex(20) + "sY9!"
    origin = f"http://{args.bind}:{args.port}"
    settings = {**connection(db, password), "PGCONNECT_TIMEOUT": "5", "PGTARGETSESSIONATTRS": "read-write",
                "DATABASE_URL": "postgresql+psycopg:///", "AUTH_BOOTSTRAP_USERNAME": "admin",
                "AUTH_BOOTSTRAP_PASSWORD": first, "AUTH_COOKIE_NAME": project + "_session",
                "ALLOWED_ORIGINS": origin, "CREDENTIAL_MASTER_KEY": base64.b64encode(secrets.token_bytes(32)).decode(),
                "API_ADMIN_TOKEN": secrets.token_urlsafe(48), "AUTO_CREATE_SCHEMA": "false"}
    api = service("backend", ["python", "-c", "import urllib.request as u;"
                              "u.urlopen('http://127.0.0.1:8000/api/health', timeout=3)"])
    api.update(env_file=["./backend.env"], volumes=["storage:/var/lib/linux-ops"], networks=["private"])
    web = service("frontend", ["wget", "-q", "-O", "/dev/null", "http://127.0.0.1/"])
    web.update(ports=[f"{args.bind}:{args.port}:80"], depends_on={"backend": {"condition": "service_healthy"}},
               networks=["private", "web"])
    services = {"backend": api, "frontend": web}
    volumes: Data = {"storage": {}}
    db_env = ""
    if db is None:
        pg = service("postgres", ["pg_isready", "-U", "platform", "-d", "platform"])
        pg.update(env_file=["./database.env"], volumes=["database:/var/lib/postgresql/data"], networks=["private"])
        services["postgres"] = pg
        volumes["database"] = {}
        api["depends_on"] = {"postgres": {"condition": "service_healthy"}}
        db_env = f"POSTGRES_DB=platform\nPOSTGRES_USER=platform\nPOSTGRES_PASSWORD={password}\n"
    else:
        api["volumes"].append("./site-ca.pem:/opt/site-ca.pem:ro")
    compose = {"name": project, "services": services, "volumes": volumes,
               "networks": {"private": {"internal": db is None}, "web": {}}}
    summary = {"project": project, "mode": args.mode, "origin": origin, "phase": "prepared"}
    if hasattr(args, "backend_network"):
        require(db is None, "only a single-host site supports backend network selection")
        api["networks"] = backend_networks(args.backend_network)
        summary["backend_network"] = args.backend_network
    if db and "lab_link" in db:
        compose["networks"]["private"] = {"external": True, "name": db["lab_link"]}
        summary["lab"] = True
    return Site(project, summary, compose, "".join(f"{k}={v}\n" for k, v in settings.items()), db_env, first)
