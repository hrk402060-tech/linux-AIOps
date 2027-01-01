from pathlib import Path

from fastapi.testclient import TestClient
import pytest
from sqlalchemy.exc import OperationalError

from src import management_app
from test_management_app import password, settings, sign_in

URL = "/api/v1/system/availability"


def test_availability_is_admin_only_and_does_not_disclose_hostnames(tmp_path: Path) -> None:
    config = settings(tmp_path)
    with TestClient(management_app.create_app(config)) as admin:
        assert admin.get(URL).status_code == 401
        temp = config.auth_bootstrap_password.get_secret_value()
        assert admin.post("/api/v1/auth/login", json={"username": "owner", "password": temp}).status_code == 200
        assert admin.get(URL).status_code == 403
        sign_in(admin, "owner", temp)
        response = admin.get(URL)
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        body = response.json()
        assert body["evidence"] == "limited"
        assert body["database"] == {"writable": True, "in_recovery": False, "synchronous_standbys": None,
                                    "streaming_standbys": None, "synchronous_commit": None}
        assert body["replica"]["api_healthy"] and len(body["replica"]["id"]) == 12
        assert admin.get(URL).json()["replica"] == body["replica"]
        assert config.database_url not in response.text
        temporary = password()
        assert admin.post("/api/v1/auth/users", json={"username": "observer", "role": "auditor",
                                                       "password": temporary}).status_code == 201
        other = TestClient(admin.app)
        sign_in(other, "observer", temporary)
        assert other.get(URL).status_code == 403


def test_query_failure_does_not_disclose_sql_or_poison_existing_view(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = settings(tmp_path)
    with TestClient(management_app.create_app(config)) as admin:
        sign_in(admin, "owner", config.auth_bootstrap_password.get_secret_value())

        def outage(*_args: object) -> None:
            raise OperationalError("hidden-db-command", {}, RuntimeError("internal"))

        monkeypatch.setattr(management_app, "_availability", outage)
        result = admin.get(URL)
        assert result.status_code == 503 and "hidden-db-command" not in result.text
        assert admin.get("/api/v1/system/status").status_code == 200
