from datetime import datetime, timezone

from fastapi.testclient import TestClient
import pytest
from sqlalchemy.dialects import mysql, postgresql
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import Session

from src.models.asset import Asset
from src.models.asset_access import UserAssetAccess
from src.models.credential import Credential, CredentialType
from src.services.asset_pages import _page_query
from test_feature_permissions import save_permissions
from test_management_reads import capture_selects as capture_selects
from test_user_asset_scope_alerts import _grant, _sign_in, _user

PATH = "/api/v1/assets"
PAGE = f"{PATH}?offset=0&limit=10"


def _row(number: int, **changes: object) -> Asset:
    values = dict(
        id=f"asset-{number:04}", name=f"Demo-{number:03}", host=f"192.0.2.{number}",
        status="online", environment="test", os_family="ubuntu", group_name="Ops",
        updated_at=datetime(2026, 12, 30, tzinfo=timezone.utc),
    )
    return Asset(**{**values, **changes})


@pytest.mark.parametrize("size", [23, 230])
def test_page_bounds_storage_and_transfer(
    client: TestClient, database_session: Session, selects: list[str], size: int,
) -> None:
    database_session.add_all(_row(i) for i in range(1, size + 1))
    database_session.commit()
    legacy = client.get(PATH).json()
    assert len(legacy) == size
    selects.clear()
    response = client.get(PAGE)
    assert response.status_code == 200
    assert response.json() == {
        "items": legacy[:10], "total": size,
        "metrics": {"total": size, "online": size, "production": 0, "unknown": 0},
    }
    assert len(response.content) < 6000
    assert len(selects) == 1 and "limit" in selects[0] and "offset" in selects[0]
    assert "encrypted_secret" not in selects[0] and ".nonce" not in selects[0]
    tag = {"If-None-Match": response.headers["etag"]}
    selects.clear()
    unchanged = client.get(PAGE, headers=tag)
    assert unchanged.status_code == 304 and not unchanged.content
    assert len(selects) == 1 and "limit" in selects[0]
    second = client.get(PATH, params={"offset": 10, "limit": 10}, headers=tag)
    assert second.status_code == 200 and second.json()["items"] == legacy[10:20]
    assert [a["id"] for a in legacy[:20]] == [f"asset-{i:04}" for i in range(size, size - 20, -1)]
    end = client.get(PATH, params={"offset": size, "limit": 10}).json()
    assert end == {**response.json(), "items": []}


def test_search_preserves_literal_substrings_and_legacy_status(
    client: TestClient, database_session: Session,
) -> None:
    database_session.add_all([
        _row(1, labels=["东区", "Batch", "a%_/b", "日志"], group_name="华东"),
        _row(2, status="offline", check_message="SSH 登录认证失败", os_family="debian"),
        _row(3, status="offline", check_message="未配置 SSH 凭据", lifecycle_status="disabled"),
        _row(4, status="offline", check_message=None, environment="production"),
        _row(5, status="unknown", labels=["batch", "东区"]),
        _row(6, lifecycle_status="archived"),
        _row(7, status="online", check_message="凭据已检查"),
    ])
    database_session.commit()
    expected = {"total": 6, "online": 2, "production": 1, "unknown": 3}
    for conditions, ids in [
        ({"query": " 华东 东区 baTch "}, [1]),
        ({"query": "东区"}, [5, 1]),
        ({"query": "%_/"}, [1]),
        ({"query": "Demo-001 192.0.2.1"}, [1]),
        ({"query": "oPS", "status": "unknown", "os_family": "debian"}, [2]),
        ({"status": "unknown"}, [5, 3, 2]),
        ({"status": "offline"}, [4]),
        ({"status": "online"}, [7, 1]),
        ({"asset_id": "asset-0004"}, [4]),
        ({"asset_id": "asset-0004", "query": "东区"}, []),
        ({"query": "没有匹配"}, []),
    ]:
        body = client.get(PATH, params={"limit": 10, **conditions}).json()
        assert body["metrics"] == expected
        assert body["total"] == len(ids)
        assert [row["id"] for row in body["items"]] == [f"asset-{i:04}" for i in ids]
    for lifecycle, total in [("enabled", 5), ("disabled", 1), ("archived", 1), ("all", 7)]:
        legacy = client.get(PATH, params={"lifecycle": lifecycle}).json()
        page = client.get(PAGE + "&lifecycle=" + lifecycle).json()
        assert page["items"] == legacy
        assert page["total"] == page["metrics"]["total"] == total


def test_visibility_applies_to_metrics_and_rows_before_paging(
    client: TestClient, database_session: Session,
) -> None:
    visible = _row(1)
    database_session.add_all([visible, _row(2, name="Hidden", environment="production")])
    database_session.commit()
    user = _user(client)
    save_permissions(client, user["id"], ["assets:read"])
    _grant(client, user, visible.id)
    admin = client.get(PAGE)
    _sign_in(client, user)
    response = client.get(PAGE, headers={"If-None-Match": admin.headers["etag"]})
    assert response.status_code == 200 and "Hidden" not in response.text
    assert [row["id"] for row in response.json()["items"]] == [visible.id]
    filtered = client.get(PAGE + "&query=Hidden").json()
    assert filtered["items"] == [] and filtered["total"] == 0
    assert filtered["metrics"] == {"total": 1, "online": 1, "production": 0, "unknown": 0}
    database_session.query(UserAssetAccess).filter_by(user_id=user["id"]).update({"can_view": False})
    database_session.commit()
    revoked = client.get(PAGE, headers={"If-None-Match": response.headers["etag"]})
    assert revoked.status_code == 200
    assert revoked.json() == {
        "items": [], "total": 0,
        "metrics": {"total": 0, "online": 0, "production": 0, "unknown": 0},
    }


def test_page_validator_covers_metrics_and_displayed_credential_summary(
    client: TestClient, database_session: Session,
) -> None:
    reference = Credential(
        id="summary", name="ref", credential_type=CredentialType.PRIVATE_KEY,
        username="ops", encrypted_secret=b"x" * 16000, nonce=b"n" * 12, key_version="v1",
    )
    database_session.add_all([_row(1), _row(2, credential=reference)])
    database_session.commit()
    path = PATH + "?limit=1"
    initial = client.get(path)
    assert initial.json()["items"][0]["credential"]["username"] == "ops"
    reference.username = "changed"
    database_session.commit()
    updated = client.get(path, headers={"If-None-Match": initial.headers["etag"]})
    assert updated.status_code == 200 and updated.json()["items"][0]["credential"]["username"] == "changed"
    database_session.add(_row(0, environment="production"))
    database_session.commit()
    changed = client.get(path, headers={"If-None-Match": updated.headers["etag"]})
    assert changed.status_code == 200 and changed.json()["metrics"]["production"] == 1
    assert changed.json()["items"] == updated.json()["items"]


def test_picker_permission_does_not_grant_management_pages(client: TestClient) -> None:
    user = _user(client)
    save_permissions(client, user["id"], ["cmdb:read"])
    _sign_in(client, user)
    assert client.get(PATH).status_code == 200
    assert client.get(PAGE).status_code == 403


@pytest.mark.parametrize("dialect", [postgresql.dialect(), mysql.dialect()], ids=["postgresql", "mysql"])
def test_label_query_is_ordered_and_only_used_for_search(dialect: Dialect) -> None:
    def compile_page(query: str) -> str:
        statement = _page_query(
            dialect.name, None, lifecycle="active", offset=0, limit=10, query=query,
            status=None, os_family=None, asset_id=None,
        )
        return str(statement.compile(dialect=dialect)).lower()

    simple = compile_page("")
    assert "json_" not in simple and "limit" in simple
    searched = compile_page("东区 Batch")
    assert "东区" not in searched
    if dialect.name == "postgresql":
        assert "json_array_elements_text" in searched and "with ordinality" in searched
        assert ".ordinality)" in searched and "string_agg" in searched
    else:
        assert "json_table" in searched and ".label order by " in searched
        assert ".pos separator ' '" in searched


@pytest.mark.parametrize("params", [
    "limit=0", "limit=101", "limit=10&offset=-1", "limit=10&status=bad",
    "limit=10&os_family=bad", "limit=10&asset_id=" + "a" * 37,
])
def test_invalid_page_inputs_are_rejected(client: TestClient, params: str) -> None:
    assert client.get(PATH + "?" + params).status_code == 422
