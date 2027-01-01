"""Disposable Docker resources for a same-engine PostgreSQL 16 rehearsal only."""
from __future__ import annotations

import os
import re
import secrets
import subprocess
import time

LABEL = "io.workposition.pg-drill"
ROLE = LABEL + ".role"
DATA = "/var/lib/postgresql/data"
IMAGE = ('{{.Id}} {{.Os}} {{.Config.Entrypoint}} {{len .Config.Volumes}} '
         '{{range $name,$v := .Config.Volumes}}{{$name}}{{end}} '
         '{{range .Config.Env}}{{if eq . "PG_MAJOR=16"}}16{{end}}{{end}}')
CONTAINER = ('{{.Id}} {{.Image}} {{.HostConfig.NetworkMode}} {{.HostConfig.RestartPolicy.Name}} '
             '{{len .HostConfig.PortBindings}} {{len .Mounts}} '
             '{{range .Mounts}}{{.Type}} {{.Name}} {{.Destination}}{{end}}')
BASEBACKUP = """set -eu
chown postgres:postgres "$PGDATA"
chmod 700 "$PGDATA"
su postgres -c 'pg_basebackup -w -D "$PGDATA" -R -X stream -c fast \
  -d "host=lab-primary user=lab_stream application_name=lab_replica connect_timeout=4 sslmode=disable"'
exec docker-entrypoint.sh postgres -c hot_standby=on
"""


def require(ok: bool, message: str) -> None:
    if not ok:
        raise RuntimeError(message)


def local_host() -> str:
    host = os.environ.get("DOCKER_HOST")
    if not host:
        result = subprocess.run(["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
                                capture_output=True, timeout=10)
        require(result.returncode == 0, "cannot identify local Docker socket")
        host = result.stdout.decode().strip()
    if not host.startswith(("unix:///", "npipe:////./pipe/")):
        raise ValueError("a local Docker engine is required")
    return host


class Lab:
    def __init__(self, image: str) -> None:
        if not re.fullmatch("sha256:[a-f0-9]{64}", image):
            raise ValueError("provide the full local image ID")
        self.host = local_host()
        self.run_id = secrets.token_hex(16)
        self.name = "mgmt-pg-drill-" + self.run_id
        self.network = ""
        self.containers: dict[str, str] = {}
        self.fenced = False
        self.image = image
        self.password = secrets.token_hex(32)
        identity = self.docker("image", "inspect", "--format", IMAGE, image)
        require(identity == f"{image} linux [docker-entrypoint.sh] 1 {DATA} 16",
                "expected the local Linux PostgreSQL 16 image")

    def docker(self, *args: str, data: bytes | None = None, env: dict[str, str] | None = None,
               timeout: int = 40) -> str:
        clean = {k: v for k, v in os.environ.items() if not k.startswith("DOCKER_")}
        result = subprocess.run(["docker", "--host", self.host, *args], env={**clean, **(env or {})},
                                input=data, capture_output=True, timeout=timeout)
        require(result.returncode == 0, f"Docker {args[0]} failed")
        return result.stdout.decode().strip()

    def labels(self, role: str) -> list[str]:
        return ["--label", LABEL + "=" + self.run_id, "--label", ROLE + "=" + role]

    def verify(self, kind: str, role: str, key: str) -> None:
        attr = ".Config.Labels" if kind == "container" else ".Labels"
        fmt = ' '.join('{{index ' + attr + ' "' + field + '"}}' for field in (LABEL, ROLE))
        require(self.docker(kind, "inspect", "--format", fmt, key) == self.run_id + " " + role,
                "refusing an unrelated Docker resource")

    def remove(self, kind: str, role: str, key: str) -> None:
        self.verify(kind, role, key)
        self.docker(kind, "rm", *(["--force"] if kind == "container" else []), key)

    def resources(self, kind: str) -> list[str]:
        selector = ["--filter", "label=" + LABEL + "=" + self.run_id]
        flags = {"container": ["-aq", "--no-trunc"], "volume": ["-q"], "network": ["-q", "--no-trunc"]}
        return self.docker(kind, "ls", *flags[kind], *selector).splitlines()

    def setup(self) -> None:
        self.network = self.docker("network", "create", "--internal", "--driver", "bridge",
                                   *self.labels("internal"), self.name)
        require(bool(re.fullmatch("[a-f0-9]{64}", self.network)), "invalid network ID")
        self.verify("network", "internal", self.network)
        require(self.docker("network", "inspect", "--format", "{{.Internal}} {{.Driver}}", self.network)
                == "true bridge", "expected an internal network")
        for role in ("primary", "candidate"):
            name = self.name + "-" + role
            require(not self.docker("volume", "ls", "-q", "--filter", "name=^" + name + "$"),
                    "refusing an existing volume")
            self.docker("volume", "create", *self.labels(role), name)
            self.verify_volume(role)

    def verify_volume(self, role: str) -> None:
        name = self.name + "-" + role
        self.verify("volume", role, name)
        fmt = "{{.Name}} {{.Driver}} {{.Scope}} {{len .Options}}"
        require(self.docker("volume", "inspect", "--format", fmt, name) == name + " local local 0",
                "expected an isolated local volume")

    def require_network(self, roles: set[str]) -> None:
        self.verify("network", "internal", self.network)
        fmt = "{{range $id,$member := .Containers}}{{$id}} {{end}}"
        members = self.docker("network", "inspect", "--format", fmt, self.network).split()
        require(set(members) == {self.containers[role] for role in roles},
                "unexpected members on the lab network")

    def start(self, role: str) -> None:
        self.verify_volume(role)
        name = self.name + "-" + role
        require(not self.docker("ps", "-aq", "--filter", "volume=" + name), "volume already attached")
        if role == "primary":
            args = ["-e", "POSTGRES_PASSWORD", self.image, "postgres", "-c", "wal_level=replica",
                    "-c", "synchronous_standby_names=lab_replica", "-c", "synchronous_commit=local"]
            env = {"POSTGRES_PASSWORD": secrets.token_hex(32)}
        else:
            args = ["-e", "PGPASSWORD", "--entrypoint", "sh", self.image, "-ec", BASEBACKUP]
            env = {"PGPASSWORD": self.password}
        cid = self.docker("create", "--pull", "never", "--restart=no", "--name", name,
                          "--network", self.network, "--network-alias", "lab-" + role,
                          "--mount", f"type=volume,source={name},target={DATA},volume-nocopy",
                          *self.labels(role), *args, env=env)
        require(bool(re.fullmatch("[0-9a-f]{64}", cid)), "invalid container ID")
        self.containers[role] = cid
        self.verify_container(role)
        self.docker("start", cid)
        deadline = time.monotonic() + 75
        while time.monotonic() < deadline:
            state = self.docker("container", "inspect", "--format", "{{.State.Status}}", cid)
            require(state == "running", role + " failed to start")
            if self.docker("exec", cid, "cat", "/proc/1/comm") == "postgres":
                try:
                    if self.query(role, "SELECT 1;", database="postgres") == "1":
                        return
                except RuntimeError:
                    require(time.monotonic() < deadline, role + " did not accept a local connection")
            time.sleep(0.3)
        raise RuntimeError(role + " readiness timeout")

    def verify_container(self, role: str) -> str:
        cid = self.containers[role]
        self.verify("container", role, cid)
        expected = f"{cid} {self.image} {self.network} no 0 1 volume {self.name}-{role} {DATA}"
        require(self.docker("container", "inspect", "--format", CONTAINER, cid) == expected,
                "unexpected container, network, mount or published port")
        return cid

    def query(self, role: str, sql: str, *, database: str = "management",
              variables: dict[str, str] | None = None, auth: bool = False) -> str:
        cid = self.containers[role]
        args = [part for k, v in (variables or {}).items() for part in ("-v", k + "=" + v)]
        return self.docker("exec", "-i", "--user", "postgres", *(["-e", "LAB_AUTH"] if auth else []),
                           cid, "psql", "-XqAt", "-h", "/var/run/postgresql", "-w", "-U", "postgres",
                           "-d", database, "-v", "ON_ERROR_STOP=1", *args, data=sql.encode(),
                           env={"LAB_AUTH": self.password} if auth else None)

    def fence(self) -> None:
        self.require_network({"primary", "candidate"})
        cid = self.verify_container("primary")
        self.docker("kill", "--signal", "KILL", cid)
        state = "{{.State.Status}} {{.State.Running}} {{.State.ExitCode}} {{.HostConfig.RestartPolicy.Name}}"
        require(self.docker("container", "inspect", "--format", state, cid) == "exited false 137 no",
                "old primary did not exit as expected")
        self.verify_container("primary")
        self.remove("container", "primary", cid)
        self.fenced = True
        self.require_fenced()

    def require_fenced(self) -> None:
        require(self.fenced, "old primary was not stopped and removed")
        self.require_network({"candidate"})
        self.verify_volume("primary")
        require(not self.docker("ps", "-aq", "--filter", "volume=" + self.name + "-primary"),
                "old primary volume was attached again")
        require(self.resources("container") == [self.containers["candidate"]], "unexpected drill members")
        self.verify_container("candidate")

    def cleanup(self) -> None:
        failed = False
        for kind in ("container", "volume", "network"):
            for key in self.resources(kind):
                attr = ".Config.Labels" if kind == "container" else ".Labels"
                fmt = '{{index ' + attr + ' "' + ROLE + '"}}'
                try:
                    role = self.docker(kind, "inspect", "--format", fmt, key)
                    roles = ("internal",) if kind == "network" else ("primary", "candidate")
                    require(role in roles, "unknown drill resource role")
                    self.remove(kind, role, key)
                except (RuntimeError, OSError, subprocess.TimeoutExpired):
                    failed = True
            if self.resources(kind):
                failed = True
        require(not failed, "drill cleanup incomplete")
