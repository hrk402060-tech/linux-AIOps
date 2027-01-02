"""Exercise real apt/dpkg on disposable, disconnected Debian target roots."""
import base64
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
from secrets import token_urlsafe
import subprocess
from tempfile import TemporaryDirectory
from typing import Iterator
from unittest.mock import MagicMock, patch
from uuid import uuid4

from fastapi.testclient import TestClient

PACKAGE = "qa-fleet"
TARGETS = ["east", "west"]
URL = "/api/v1/patches/fleets"


def build(repo: Path) -> None:
    repo.mkdir()
    control = repo / "source/DEBIAN/control"
    control.parent.mkdir(parents=True)
    content = repo / "source/usr/share/qa-fleet/version"
    content.parent.mkdir(parents=True)
    packages = []
    for version in ("1.0", "2.0"):
        metadata = (f"Package: {PACKAGE}\nVersion: {version}\nArchitecture: amd64\n"
                    "Maintainer: Test <qa@example.invalid>\nDescription: isolated package\n")
        control.write_text(metadata)
        content.write_text(version)
        name = repo / f"{version}.deb"
        subprocess.run(["dpkg-deb", "--build", str(repo / "source"), str(name)], timeout=15, check=True)
        packages.append(metadata + f"Filename: ./{name.name}\nSize: {name.stat().st_size}\n"
                        f"SHA256: {hashlib.sha256(name.read_bytes()).hexdigest()}\n")
    (repo / "Packages").write_text("\n".join(packages))


def configure(root: Path, repo: Path) -> dict[str, str]:
    for directory in ("etc/-", "var/lib/dpkg/updates", "var/lib/apt/lists/partial", "var/cache/apt/archives/partial",
                      "var/log/apt"):
        (root / directory).mkdir(parents=True)
    db = root / "var/lib/dpkg"
    (db / "status").touch()
    (root / "etc/sources.list").write_text(f"deb [trusted=yes] file:{repo} ./\n")
    config = root / "apt.conf"
    config.write_text(f"""
Dir::Etc "{root}/etc";
Dir::Etc::parts "-";
Dir::Etc::sourceparts "-";
Dir::Etc::sourcelist "{root}/etc/sources.list";
Dir::State "{root}/var/lib/apt";
Dir::State::status "{db}/status";
Dir::Cache "{root}/var/cache/apt";
Dir::Log "{root}/var/log/apt";
DPkg::Options {{ "--root={root}"; "--log={root}/var/log/dpkg.log"; }};
Dpkg::Use-Pty "false";
APT::Sandbox::User "root";
""")
    env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "APT_CONFIG": str(config), "DPKG_ADMINDIR": str(db),
           "LC_ALL": "C", "DEBIAN_FRONTEND": "noninteractive"}
    subprocess.run(["apt-get", "update"], env=env, timeout=20, check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["dpkg", f"--root={root}", f"--log={root}/var/log/dpkg.log", "-i", str(repo / "1.0.deb")],
                   check=True, timeout=12)
    return env


@contextmanager
def synthetic(asset: MagicMock, *_: object) -> Iterator[MagicMock]:
    client = MagicMock()
    client.host = asset.id
    client.get_transport.return_value.get_remote_server_key.return_value.fingerprint = "fixture-" + client.host
    yield client


def exercise(client: TestClient, tmp: Path) -> None:
    from src.models.asset import Asset, AssetEnvironment, OsFamily
    from src.models.credential import Credential, CredentialType
    from src.models.vulnerability import VulnerabilityCase, VulnerabilityFinding
    from src.services.auth import create_user

    runtime = client.app.state
    vault = runtime.credential_vault
    payload, nonce = vault.encrypt(token_urlsafe(32), "qa", CredentialType.PASSWORD.value)
    password = token_urlsafe(24) + "Aa1!"
    with runtime.session_factory() as db:
        db.add(Credential(id="qa", name="qa", username="qa", credential_type=CredentialType.PASSWORD,
                          encrypted_secret=payload, nonce=nonce, key_version=vault.key_version))
        for n, name in enumerate(TARGETS):
            db.add(Asset(id=name, name=name, host=f"192.0.2.{n+1}", ssh_port=22,
                         os_family=OsFamily.DEBIAN, environment=AssetEnvironment.TEST, credential_id="qa"))
            db.add(VulnerabilityCase(id=name, asset_id=name, asset_name=name, cve_id="qa", status="open",
                                     audit_history=[]))
            db.add(VulnerabilityFinding(
                id=name, asset_id=name, asset_name=name, case_id=name, scan_task_id="scan", scan_task_name="qa",
                knowledge_version="qa", cve_id="qa", advisory_id="qa", title="fixture", severity="high",
                package_name=PACKAGE, installed_version="1.0", fixed_version="2.0", source_name="qa",
                conclusion="confirmed", confidence="high", evidence_chain=[],
            ))
        create_user(db, "fleet-admin", password, "admin")
    assert client.post("/api/v1/auth/login", json={"username": "fleet-admin", "password": password}).status_code == 200
    key = str(uuid4())
    response = client.post(URL, json={"id": key, "size": 1, "groups": [[n] for n in TARGETS]})
    assert response.status_code == 201, response.text
    detail = f"{URL}/{key}"
    for i, expected in enumerate((("2.0", "1.0"), ("2.0", "2.0"), ("2.0", "1.0"), ("1.0", "1.0"))):
        _wave(client, detail, i)
        for host, version in zip(TARGETS, expected, strict=True):
            root = tmp / host
            assert (root / "usr/share/qa-fleet/version").read_text() == version
            status = subprocess.check_output(["dpkg-query", f"--admindir={root}/var/lib/dpkg", "-W", PACKAGE],
                                             text=True, timeout=8)
            assert status.strip() == f"{PACKAGE}\t{version}"
        print("WAVE_OK", i + 1, expected)


def _wave(client: TestClient, detail: str, index: int) -> None:
    expected = ("pending", "complete", "pending", "rolled_back")
    for action in ("rollback" if index == 2 else "preview", "execute"):
        payload = {"version": client.get(detail).json()["version"], "action": action}
        if action == "execute":
            payload.update(reason="隔离验证", confirmation="确认本批回退" if index >= 2 else "确认本批更新")
        reply = client.post(detail + "/commands", json=payload)
        assert reply.status_code == 202, reply.text
        status = client.get(detail).json()
        assert status["state"] == (expected[index] if action == "execute" else "ready"), status.get("issue")


def main() -> None:
    if (not __debug__ or os.getuid() != 0 or not Path("/.dockerenv").is_file()
            or not os.statvfs("/").f_flag & os.ST_RDONLY or os.listdir("/sys/class/net") != ["lo"]):
        raise SystemExit("requires a disposable Debian container: root, --network none --read-only --tmpfs /tmp")
    with TemporaryDirectory() as directory:
        tmp = Path(directory)
        repo = tmp / "repo"
        build(repo)
        roots = {target: configure(tmp / target, repo) for target in TARGETS}
        os.environ.update(DATABASE_URL=f"sqlite:///{tmp}/qa.db", API_ADMIN_TOKEN=token_urlsafe(32),
                          CREDENTIAL_MASTER_KEY=base64.b64encode(os.urandom(32)).decode(), AUTO_CREATE_SCHEMA="true",
                          DIAGNOSTIC_WORKERS_ENABLED="false", PLATFORM_DATA_WORKERS_ENABLED="false",
                          KUBERNETES_COLLECTION_WORKERS_ENABLED="false")
        from src.main import app
        from src.services import apt_patch, patch_execution, rpm_patch

        def run(client: MagicMock, command: str, deadline: float) -> tuple[int, str]:
            cmd = command.replace("/run/lock/linux-aiops-patch.lock", str(tmp / client.host / "package.lock"))
            result = subprocess.run(["/bin/sh", "-c", cmd], env=roots[client.host], cwd=tmp,
                                    capture_output=True, text=True, timeout=20)
            if result.returncode:
                print("APT_FAILURE", result.returncode, result.stderr[-250:])
            return result.returncode, result.stdout

        with patch.object(patch_execution, "open_client", synthetic), patch.object(apt_patch, "_run", run), \
                patch.object(rpm_patch, "_run", run), TestClient(app) as client:
            exercise(client, tmp)


if __name__ == "__main__":
    main()
