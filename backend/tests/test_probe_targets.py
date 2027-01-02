from datetime import datetime, timedelta, timezone
from unittest.mock import Mock
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from probe_scope_support import sign_in
from src.models.asset import Asset, AssetEnvironment, AssetLifecycleStatus, OsFamily
from src.models.auth import User
from src.models.cmdb import CmdbServiceApi, CmdbServiceAsset
from src.models.platform_setting import PlatformSetting
from src.services import probe_http, probe_schedule, probes
from src.services import recovery_evidence
from test_probe_schedule import FORM, URL, login
from test_probes_api import create_payload, seed_target

ALLOW = "192.0.2.0/24"
FIRST, SECOND, VIP = "192.0.2.40", "192.0.2.41", "192.0.2.45"


@pytest.fixture
def group(
    client: TestClient, database_session: Session, monkeypatch: pytest.MonkeyPatch,
) -> dict:
    client.app.state.runtime_settings.probe_allowed_cidrs = ALLOW
    service, primary = seed_target(database_session)
    extra = Asset(id=str(uuid4()), name="app-2", host=SECOND, os_family=OsFamily.UBUNTU,
                  environment=AssetEnvironment.TEST)
    api = CmdbServiceApi(id=str(uuid4()), name="Ready", code="READY", service_id=service,
                         http_method="HEAD", path="/ready")
    relation = CmdbServiceAsset(id=str(uuid4()), service_id=service, asset_id=extra.id)
    database_session.add_all([extra, api, relation])
    database_session.commit()
    monkeypatch.setattr(probe_http, "_platform_addresses", lambda: set())
    monkeypatch.setattr(probe_http, "_resolve", Mock(return_value={FIRST, SECOND}))
    monkeypatch.setattr(probes, "check_http", Mock(side_effect=AssertionError("no outbound request")))
    return create_payload(service, primary, api_id=api.id, method="HEAD",
                          url="https://www.example.test/ready", targets={"kind": "members", "asset_ids": [extra.id]})


def vip(group: dict) -> dict:
    return {**group, "url": f"https://{VIP}/ready",
            "targets": {"kind": "vip", "addresses": [VIP], "approved": True}}


def measure(url: str, method: str, expected: int, timeout: int, address: str) -> dict:
    assert method == "HEAD" and url.endswith("/ready")
    unhealthy = address == SECOND
    return dict(status="unhealthy" if unhealthy else "healthy", http_status=503 if unhealthy else 200,
                latency_ms=9, error_code="http_status_mismatch" if unhealthy else None)


def test_multi_ip_results_and_scope(
    client: TestClient, database_session: Session, group: dict, monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert client.post(URL, json=group).status_code == 403
    login(client, database_session)
    created = client.post(URL, json=group)
    assert created.status_code == 201, created.text
    uid = created.json()["id"]
    send = Mock(side_effect=measure)
    monkeypatch.setattr(probes, "check_http", send)
    response = client.post(f"{URL}/{uid}/run")
    assert response.status_code == 201
    run = response.json()
    assert run["status"] == "unhealthy" and run["http_status"] is None
    records = run["config_snapshot"]["endpoints"]
    assert {r["address"]: r["http_status"] for r in records} == {FIRST: 200, SECOND: 503}
    assert send.call_count == 2
    assert client.get(URL).json()["items"][0]["targets"] == {"kind": "members", "count": 2}
    client.headers["Authorization"] = "Bearer " + client.app.state.api_admin_token
    sign_in(client, database_session, [group["asset_id"]])
    assert client.get(URL).json()["total"] == 0
    assert client.get(f"{URL}/{uid}/runs").status_code == 403
    assert client.post(f"{URL}/{uid}/run").status_code == 403
    assert client.patch(f"{URL}/{uid}", json={"status": "disabled"}).status_code == 403


def test_vip_must_be_explicit_and_match_fixed_api(
    client: TestClient, database_session: Session, group: dict, monkeypatch: pytest.MonkeyPatch,
) -> None:
    approved = vip(group)
    assert client.post(URL, json=approved).status_code == 403
    login(client, database_session)
    for invalid in (
        {**approved, "api_id": None}, {**approved, "url": f"https://{VIP}/other"},
        {**approved, "url": f"https://{SECOND}/ready"}, {**approved, "method": "GET"},
        {**approved, "targets": {"kind": "vip", "addresses": [VIP]}},
        {**approved, "targets": {"kind": "vip", "addresses": [VIP, VIP], "approved": True}},
        {**group, "targets": {"kind": "members", "asset_ids": [group["asset_id"]]}},
        {**group, "targets": {"kind": "members", "asset_ids": [str(uuid4())]}},
    ):
        assert client.post(URL, json=invalid).status_code in (400, 422)
    uid = client.post(URL, json=approved).json()["id"]
    monkeypatch.setattr(probes, "check_http", measure)
    response = client.post(f"{URL}/{uid}/run")
    assert response.json()["config_snapshot"]["endpoints"][0]["address"] == VIP
    assert response.json()["status"] == "healthy"


@pytest.mark.parametrize("case", ["extra", "missing", "moved", "disabled", "owner", "catalog", "unbound", "network"])
def test_schedule_stops_before_any_request_on_change(
    client: TestClient, database_session: Session, group: dict, monkeypatch: pytest.MonkeyPatch, case: str,
) -> None:
    owner = login(client, database_session)
    uid = client.post(URL, json=group).json()["id"]
    assert client.put(f"{URL}/{uid}/schedule", json=FORM).status_code == 200
    second_id = group["targets"]["asset_ids"][0]
    if case in ("extra", "missing"):
        monkeypatch.setattr(probe_http, "_resolve", lambda _: {FIRST, SECOND, VIP} if case == "extra" else {FIRST})
    elif case == "moved":
        database_session.get(Asset, second_id).host = VIP
    elif case == "disabled":
        database_session.get(Asset, second_id).lifecycle_status = AssetLifecycleStatus.DISABLED
    elif case == "owner":
        database_session.get(User, owner.id).enabled = False
    elif case == "catalog":
        database_session.get(CmdbServiceApi, group["api_id"]).path = "/other"
    elif case == "unbound":
        database_session.delete(database_session.scalar(select(CmdbServiceAsset).where(
            CmdbServiceAsset.asset_id == second_id)))
    else:
        assert client.put(URL + "/policy", json={"allowed_cidrs": FIRST + "/32"}).status_code == 200
    database_session.commit()
    probe_schedule.tick(client.app.state.session_factory, ALLOW, datetime.now(timezone.utc) + timedelta(minutes=6))
    client.headers["Authorization"] = "Bearer " + client.app.state.api_admin_token
    assert client.get(URL).json()["items"][0]["schedule"]["last_status"] == "blocked"
    assert client.get(f"{URL}/{uid}/runs").json()["total"] == 0


def test_missing_binding_is_not_a_single_target_fallback(
    client: TestClient, database_session: Session, group: dict, monkeypatch: pytest.MonkeyPatch,
) -> None:
    login(client, database_session)
    uid = client.post(URL, json=group).json()["id"]
    database_session.delete(database_session.get(PlatformSetting, "http_probe.targets." + uid))
    database_session.commit()
    monkeypatch.setattr(probe_http, "_resolve", lambda _: {FIRST})
    assert client.post(f"{URL}/{uid}/run").status_code == 400


@pytest.mark.parametrize("mode", ["vip", "members"])
def test_multi_address_never_serves_as_single_asset_recovery_evidence(
    client: TestClient, database_session: Session, group: dict, mode: str,
) -> None:
    login(client, database_session)
    uid = client.post(URL, json=vip(group) if mode == "vip" else group).json()["id"]
    primary = database_session.get(Asset, group["asset_id"])
    assert recovery_evidence.options(database_session, primary)["probes"] == []
    with pytest.raises(ValueError):
        recovery_evidence.configuration(database_session, primary, uid)
