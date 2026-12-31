from fastapi.testclient import TestClient

EMAIL = "/api/v1/alert-notification-config"
HOOK = "/api/v1/system/notification-channel"


def current_version(client: TestClient, path: str) -> dict[str, str]:
    response = client.get(path)
    assert response.status_code == 200
    return {"If-Match": response.json()["revision"]}
