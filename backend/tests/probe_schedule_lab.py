"""Run with `python tests/probe_schedule_lab.py <local-backend-image>`; no external network."""
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

DOMAIN = "health.probe.test"


def serve() -> None:
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Health(BaseHTTPRequestHandler):
        def do_HEAD(self) -> None:
            assert self.headers["Host"] == DOMAIN + ":8090" and self.path == "/health"
            self.send_response(204)
            self.end_headers()

    HTTPServer(("0.0.0.0", 8090), Health).handle_request()


def verify() -> None:
    import base64
    from datetime import datetime, timedelta, timezone
    import secrets
    import socket
    from sqlalchemy import select

    os.environ.update(DATABASE_URL="sqlite:////tmp/lab.db", API_ADMIN_TOKEN=secrets.token_hex(32),
                      CREDENTIAL_MASTER_KEY=base64.b64encode(os.urandom(32)).decode())
    from src.database import Base
    from src.main import app
    from src.models.asset import Asset, AssetEnvironment, OsFamily
    from src.models.auth import User
    from src.models.cmdb import CmdbApplication, CmdbBusiness, CmdbService, CmdbServiceAsset
    from src.models.probes import HttpProbeRun
    from src.schemas.probes import ProbeCreate
    from src.services import probe_schedule, probes
    from src.services.probe_plans import Edit

    ip = socket.gethostbyname(DOMAIN + ".")
    approved = ip + "/32"
    factory = app.state.session_factory
    with factory() as db:
        Base.metadata.create_all(db.get_bind())
        user = User(id=str(uuid4()), username="scheduled", role="admin", password_hash="unused")
        asset = Asset(id=str(uuid4()), name="web", host=ip, os_family=OsFamily.UBUNTU, environment=AssetEnvironment.TEST)
        business = CmdbBusiness(id=str(uuid4()), code="PROBE", name="Probe")
        application = CmdbApplication(id=str(uuid4()), business_id=business.id, code="APP", name="App")
        service = CmdbService(id=str(uuid4()), application_id=application.id, code="API", name="API")
        relation = CmdbServiceAsset(id=str(uuid4()), service_id=service.id, asset_id=asset.id)
        db.add_all([user, asset, business, application, service, relation])
        db.commit()
        form = ProbeCreate(service_id=service.id, asset_id=asset.id, name="health", method="HEAD",
                           url=f"http://{DOMAIN}:8090/health", expected_status=204)
        uid = str(probes.create_probe(db, form, user.username, approved)["id"])
        probes.configure_schedule(db, uid, Edit(interval_minutes=1, expected_version=0), user.id, user.username, approved)
    when = datetime.now(timezone.utc) + timedelta(minutes=2)
    probe_schedule.tick(factory, approved, when)
    probe_schedule.tick(factory, approved, when)
    with factory() as db:
        item = db.scalars(select(HttpProbeRun)).one()
        assert item.status == "healthy" and item.http_status == 204, item.error_code
        assert item.config_snapshot["address"] == ip and item.config_snapshot["trigger"] == "schedule"
    print("PROBE_OK DNS+HEAD+Host:port, scheduled 204 x1, history x1")


def docker(*args: str) -> str:
    return subprocess.check_output(["docker", *args], timeout=50, text=True).strip()


def lab(image: str) -> None:
    source = Path(__file__).resolve()
    flags = ["--pull", "never", "--read-only", "--tmpfs", "/tmp", "--mount",
             f"type=bind,src={source},dst=/lab.py,readonly", "--entrypoint", "python"]
    uid = uuid4().hex
    network = docker("network", "create", "--internal", "probe-" + uid)
    try:
        flags.extend(["--network", network])
        server = docker("run", "-d", *flags, "--network-alias", DOMAIN, image, "-B", "/lab.py", "--serve")
        try:
            print(docker("run", "--rm", *flags, "--mount",
                         f"type=bind,src={source.parents[1] / 'src'},dst=/app/src,readonly",
                         "-e", "PYTHONPATH=/app", image, "-B", "/lab.py", "--verify"))
            assert docker("wait", server) == "0"
        finally:
            docker("rm", "-f", server)
    finally:
        docker("network", "rm", network)


if __name__ == "__main__":
    if sys.argv[1] == "--serve":
        serve()
    elif sys.argv[1] == "--verify":
        verify()
    else:
        lab(sys.argv[1])
