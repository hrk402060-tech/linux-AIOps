import base64
from collections.abc import Generator
import os
from pathlib import Path
import sys
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT))
os.environ.setdefault(
    "CREDENTIAL_MASTER_KEY", base64.b64encode(bytes(range(32))).decode("ascii")
)
os.environ.setdefault("API_ADMIN_TOKEN", "test-admin-token-with-at-least-32-characters")
os.environ["KUBERNETES_COLLECTION_WORKERS_ENABLED"] = "false"
os.environ["PLATFORM_DATA_WORKERS_ENABLED"] = "false"


@pytest.fixture
def isolated_pg() -> Generator[tuple[Engine, str], None, None]:
    value = os.environ.get("K8S_PG_TEST_URL")
    if not value:
        pytest.skip("Requires a dedicated PostgreSQL test container")
    from src.main import create_app  # noqa: F401 -- register the schema in standalone PG tests

    schema = f"k8s_test_{uuid4().hex}"
    root = create_engine(value)
    with root.begin() as connection:
        connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
    url = make_url(value).update_query_dict({"options": f"-csearch_path={schema}"})
    engine = create_engine(url)
    try:
        yield engine, url.render_as_string(hide_password=False)
    finally:
        engine.dispose()
        with root.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')
        root.dispose()


@pytest.fixture
def client(tmp_path: Path) -> Generator[TestClient, None, None]:
    from src.config import Settings
    from src.main import create_app

    encoded_key = base64.b64encode(bytes(range(32))).decode("ascii")
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'credentials.db'}",
        credential_master_key=encoded_key,
        credential_key_version="test-v1",
        api_admin_token="test-admin-token-with-at-least-32-characters",
        auto_create_schema=True,
        diagnostic_workers_enabled=False,
    )
    with TestClient(
        create_app(settings),
        headers={"Authorization": "Bearer test-admin-token-with-at-least-32-characters"},
    ) as test_client:
        yield test_client


@pytest.fixture
def database_session(client: TestClient) -> Generator[Session, None, None]:
    session = client.app.state.session_factory()
    try:
        yield session
    finally:
        session.close()
