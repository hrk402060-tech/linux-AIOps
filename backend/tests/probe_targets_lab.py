"""Run with `python tests/probe_targets_lab.py <local-backend-image>`; isolated Docker network."""
from contextlib import ExitStack
import os
from pathlib import Path
import sys
from uuid import uuid4

WEB = "group.probe.test"
VIP = "vip.probe.test"


def serve(domain: str) -> None:
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Health(BaseHTTPRequestHandler):
        def do_HEAD(self) -> None:
            assert self.headers["Host"] == domain + ":8090" and self.path == "/ready"
            self.send_response(204)
            self.end_headers()

    HTTPServer(("0.0.0.0", 8090), Health).handle_request()


def execute(first: str, second: str, vip: str, allowed: str) -> None:
    from datetime import datetime, timedelta, timezone
    from sqlalchemy import select
    from src.database import Base
    from src.main import app
    from src.models.asset import Asset, AssetEnvironment, OsFamily
    from src.models.auth import User
    from src.models.cmdb import CmdbApplication, CmdbBusiness, CmdbService, CmdbServiceApi, CmdbServiceAsset
    from src.models.probes import HttpProbeRun
    from src.schemas.probes import ProbeCreate
    from src.services import probe_schedule, probes
    from src.services.probe_plans import Edit

    factory = app.state.session_factory
    with factory() as db:
        Base.metadata.create_all(db.get_bind())
        user = User(id=str(uuid4()), username="scheduled", role="admin", password_hash="unused")
        assets = [Asset(id=str(uuid4()), name="web" + str(n), host=ip, os_family=OsFamily.UBUNTU,
                        environment=AssetEnvironment.TEST) for n, ip in enumerate([first, second])]
        business = CmdbBusiness(id=str(uuid4()), code="PROBE", name="Probe")
        app_row = CmdbApplication(id=str(uuid4()), business_id=business.id, code="APP", name="App")
        service = CmdbService(id=str(uuid4()), application_id=app_row.id, code="API", name="API")
        api = CmdbServiceApi(id=str(uuid4()), service_id=service.id, name="Readiness", code="R",
                             http_method="HEAD", path="/ready")
        links = [CmdbServiceAsset(id=str(uuid4()), service_id=service.id, asset_id=a.id) for a in assets]
        db.add_all([user, *assets, business, app_row, service, api, *links])
        db.commit()
        for domain, spec in [(WEB, {"kind": "members", "asset_ids": [assets[1].id]}),
                             (VIP, {"kind": "vip", "addresses": [vip], "approved": True})]:
            form = ProbeCreate(service_id=service.id, asset_id=assets[0].id, name=domain, method="HEAD",
                               url=f"http://{domain}:8090/ready", expected_status=204, api_id=api.id, targets=spec)
            uid = str(probes.create_probe(db, form, user.username, allowed, target_owner=user.id)["id"])
            probes.configure_schedule(db, uid, Edit(interval_minutes=1, expected_version=0), user.id, user.username, allowed)
    when = datetime.now(timezone.utc) + timedelta(minutes=2)
    probe_schedule.tick(factory, allowed, when)
    probe_schedule.tick(factory, allowed, when)
    with factory() as db:
        items = db.scalars(select(HttpProbeRun)).all()
        assert len(items) == 2 and all(run.status == "healthy" and run.http_status == 204 for run in items)
        groups = {run.config_snapshot["name"]: {r["address"] for r in run.config_snapshot["endpoints"]} for run in items}
        assert groups == {WEB: {first, second}, VIP: {vip}}
    print("PROBE_GROUP_OK DNS x2 + VIP x1, Host:port, scheduled HEAD 204 x3, history x2")


def lab(image: str) -> None:
    from probe_schedule_lab import docker
    source = Path(__file__).resolve()
    with ExitStack() as cleanup:
        network = docker("network", "create", "--internal", "probe-group-" + uuid4().hex)
        cleanup.callback(docker, "network", "rm", network)
        flags = ["--pull", "never", "--read-only", "--tmpfs", "/tmp", "--mount",
                 f"type=bind,src={source},dst=/lab.py,readonly", "--entrypoint", "python", "--network", network]
        servers = []
        for domain in (WEB, WEB, VIP):
            server = docker("run", "-d", *flags, "--network-alias", domain, image, "-B", "/lab.py", "--serve", domain)
            cleanup.callback(docker, "rm", "-f", server)
            servers.append(server)
        print(docker("run", "--rm", *flags, "--mount",
                     f"type=bind,src={source.parents[1] / 'src'},dst=/app/src,readonly",
                     "-e", "PYTHONPATH=/app", image, "-B", "/lab.py", "--verify"))
        for server in servers:
            assert docker("wait", server) == "0"


if __name__ == "__main__":
    if sys.argv[1] == "--serve":
        serve(sys.argv[2])
    elif sys.argv[1] == "--verify":
        import base64
        import secrets
        import socket
        os.environ.update(DATABASE_URL="sqlite:////tmp/lab.db", API_ADMIN_TOKEN=secrets.token_hex(32),
                          CREDENTIAL_MASTER_KEY=base64.b64encode(os.urandom(32)).decode())
        a, b = sorted(set(socket.gethostbyname_ex(WEB + ".")[2]))
        v = socket.gethostbyname(VIP + ".")
        execute(a, b, v, ",".join(ip + "/32" for ip in (a, b, v)))
    else:
        lab(sys.argv[1])
