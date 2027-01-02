"""No Kubernetes network or production credentials: exercise the HTTP boundary and Helm arguments."""
import hashlib
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from src.models.auth import User
from src.models.kubernetes_operation import KubernetesOperation
from test_kubernetes_operations import APPROVE, as_user, requester, setup_cluster

pytest_plugins = ("test_kubernetes_clusters_api",)
NS_UID = str(uuid4())
ENDPOINT = "https://192.0.2.20:6443"
CONFIG = b"---\napiVersion: v1\nkind: ConfigMap\nmetadata: {name: portal}\ndata: {color: blue}\n"


def test_disabled_native_helm(kclient: TestClient) -> None:
    url = setup_cluster(kclient)[0].removesuffix("/operations") + "/helm-native"
    assert kclient.get(url).json()["items"] == []
    assert kclient.get(url + "/portal").status_code == 404
    as_user(kclient, "operator")
    assert kclient.get(url).status_code == 403
    kclient.cookies.clear()
    assert kclient.get(url).status_code == 401


class Stub:
    """Store release metadata and materialized manifests, never implement admission or approvals."""

    def __init__(self) -> None:
        self.history: list[dict[str, Any]] = []
        self.manifests: list[bytes] = []
        self.writes: list[str] = []
        self.rendered = CONFIG
        self.drop = False

    def run(self, directory: Path, args: list[str], **kwargs: object) -> bytes:
        command = args[0]
        assert kwargs.get("online", False) == (command not in {"template", "show"})
        if command == "show":
            return b"name: portal\nversion: " + (directory / "chart.tgz").read_bytes()
        if command == "template":
            assert json.loads((directory / "values.json").read_text())["color"] == "private-blue"
            return self.rendered
        if command == "list":
            if not self.history:
                return b"[]"
            return json.dumps([dict(self.history[-1], name="portal", namespace="payments",
                                    revision=str(len(self.history)))]).encode()
        if command == "history":
            return json.dumps(self.history).encode()
        if command == "status":
            return json.dumps(dict(name="portal", namespace="payments", version=len(self.history),
                                   info={"status": self.history[-1]["status"]})).encode()
        if command == "get":
            return self.manifests[int(args[args.index("--revision") + 1]) - 1]
        assert command in {"install", "upgrade", "rollback", "uninstall"} and "--no-hooks" in args
        self.writes.append(command)
        if command == "uninstall":
            self.history.clear()
            self.manifests.clear()
            return b""
        if self.history:
            self.history[-1]["status"] = "superseded"
        if command == "rollback":
            chart = self.history[int(args[2]) - 1]["chart"]
            manifest = self.manifests[int(args[2]) - 1]
        else:
            assert "--skip-crds" in args and "--post-renderer" in args
            chart = "portal-" + (directory / "chart.tgz").read_text()
            manifest = self.rendered
        self.manifests.append(manifest)
        description = f"Rollback to {args[2]}" if command == "rollback" else args[args.index("--description") + 1]
        self.history.append(dict(chart=chart, status="deployed", revision=len(self.history) + 1,
                                 description=description))
        if self.drop:
            raise TimeoutError("private-blue")
        return b""


class Lab:
    def __init__(self, client: TestClient, root: Path, patch: pytest.MonkeyPatch) -> None:
        from src.services import helm_native_cli as cli

        self.stub = Stub()
        self.client = client
        self.generic, meta = setup_cluster(client)
        self.url = self.generic.removesuffix("/operations") + "/helm-native"
        self.payload = dict(expected_revision=meta["expected_revision"], target="portal", mode="install",
                            version="1.0.0", values="color: private-blue")
        self.root = root
        (root / "helm-agent").mkdir()
        (root / "helm-agent" / "token").write_bytes(b"isolated-token")
        (root / "helm-agent" / "ca.crt").write_bytes(b"isolated-ca")
        versions = []
        for version in ("1.0.0", "2.0.0"):
            (root / f"{version}.tgz").write_bytes(version.encode())
            versions.append(dict(version=version, file=f"{version}.tgz",
                                 digest="sha256:" + hashlib.sha256(version.encode()).hexdigest()))
        self.target = dict(id="portal", chart="portal", release="portal", namespace="payments",
                           namespace_uid=NS_UID, identity="helm-agent", endpoint=ENDPOINT, writable=True,
                           cluster_id=self.generic.split("/")[-2], versions=versions)
        self.save()
        (root / "plans.json").write_bytes(b"[]")
        client.app.state.runtime_settings.kubernetes_delivery_root = str(root)
        as_user(client)
        requester(client)
        patch.setattr(cli, "verify_identity", lambda *args: "system:serviceaccount:payments:linux-ops-helm-agent")
        patch.setattr(cli, "namespace_uid", lambda *args: NS_UID)
        patch.setattr(cli.Helm, "run", self.stub.run)

    def save(self) -> None:
        (self.root / "helm-charts.json").write_text(json.dumps([self.target]), encoding="utf-8")

    def post(self, path: str, body: dict[str, Any], status: int = 200) -> dict[str, Any]:
        res = self.client.post(self.url + path, json=body)
        assert res.status_code == status, res.text
        assert not any(text in res.text for text in ("private-blue", "isolated-token", "isolated-ca"))
        return res.json()

    def approve(self) -> str:
        preview = self.post("/preview", self.payload)
        body = {**self.payload, "preview": preview["digest"], "reason": "业务系统版本调整", "request_id": str(uuid4())}
        row = self.post("/requests", body, 201)
        assert self.post("/requests", body, 201)["id"] == row["id"]
        path = "/requests/" + row["id"]
        self.post(path + "/review", APPROVE, 409)
        self.client.cookies.set(self.client.app.state.runtime_settings.auth_cookie_name, "review-admin")
        assert self.post(path + "/review", APPROVE)["status"] == "approved"
        self.post(path + "/execute", {"confirmation": "payments/portal"}, 409)
        requester(self.client)
        self.post(path + "/execute", {"confirmation": "other/portal"}, 409)
        return path

    def execute(self) -> None:
        path = self.approve()
        assert self.post(path + "/execute", {"confirmation": "payments/portal"})["status"] == "succeeded"
        self.post(path + "/execute", {"confirmation": "payments/portal"}, 409)


@pytest.fixture
def lab(kclient: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Lab:
    return Lab(kclient, tmp_path, monkeypatch)


def test_cli_lifecycle(lab: Lab) -> None:
    catalog = lab.client.get(lab.url)
    assert catalog.headers["cache-control"] == "no-store" and ".tgz" not in catalog.text
    assert len(catalog.json()["items"][0]["versions"]) == 2
    lab.execute()
    lab.payload.update(mode="upgrade", version="2.0.0")
    lab.execute()
    lab.payload = dict(expected_revision=lab.payload["expected_revision"], target="portal", mode="rollback", revision=1)
    lab.execute()
    state = lab.client.get(lab.url + "/portal").json()
    assert [r["version"] for r in state["history"]] == ["1.0.0", "2.0.0", "1.0.0"]
    lab.payload = dict(expected_revision=lab.payload["expected_revision"], target="portal", mode="uninstall")
    lab.execute()
    assert lab.client.get(lab.url + "/portal").json()["history"] == []
    assert lab.stub.writes == ["install", "upgrade", "rollback", "uninstall"]
    assert lab.client.get(lab.generic).json()["total"] == 0
    with lab.client.app.state.session_factory() as session:
        for row in session.scalars(select(KubernetesOperation)):
            assert "private-blue" not in row.summary
            assert not row.active_cluster_id


@pytest.mark.parametrize("invalid", ["uid", "identity", "source", "namespace", "hook", "secret", "values", "url"])
def test_fail_closed(lab: Lab, monkeypatch: pytest.MonkeyPatch, invalid: str) -> None:
    from src.services import helm_native_cli as cli
    if invalid == "uid":
        monkeypatch.setattr(cli, "namespace_uid", lambda *args: str(uuid4()))
    elif invalid == "identity":
        monkeypatch.setattr(cli, "verify_identity", lambda *args: "system:serviceaccount:other:linux-ops-helm-agent")
    elif invalid == "source":
        (lab.root / "1.0.0.tgz").write_bytes(b"replacement")
    elif invalid == "namespace":
        lab.stub.rendered = CONFIG.replace(b"name: portal", b"name: portal, namespace: other")
    elif invalid == "hook":
        lab.stub.rendered = CONFIG.replace(b"name: portal", b"name: portal, annotations: {helm.sh/hook: test}")
    elif invalid == "secret":
        lab.stub.rendered = CONFIG.replace(b"ConfigMap", b"Secret")
    elif invalid == "values":
        lab.payload["values"] += "\ncolor: duplicate"
    else:
        lab.payload["url"] = "private-blue"
    response = lab.client.post(lab.url + "/preview", json=lab.payload)
    assert response.status_code in {409, 422} and "private-blue" not in response.text
    assert not lab.stub.writes


@pytest.mark.parametrize("change", ["render", "role", "binding", "disable", "ca"])
def test_approval_drift(lab: Lab, change: str) -> None:
    path = lab.approve()
    if change == "render":
        lab.stub.rendered = CONFIG.replace(b"blue", b"green")
    elif change == "role":
        with lab.client.app.state.session_factory() as session:
            session.execute(update(User).where(User.username == "review-admin").values(enabled=False))
            session.commit()
    elif change == "ca":
        (lab.root / "helm-agent" / "ca.crt").write_bytes(b"new-ca")
    else:
        lab.target.update({"writable": False} if change == "disable" else {"namespace_uid": str(uuid4())})
        lab.save()
    lab.post(path + "/execute", {"confirmation": "payments/portal"}, 409)
    assert not lab.stub.writes


def test_lost_response_only_reconciles_the_original_release(lab: Lab) -> None:
    path = lab.approve()
    lab.stub.drop = True
    assert lab.post(path + "/execute", {"confirmation": "payments/portal"})["status"] == "unknown"
    lab.post(path + "/execute", {"confirmation": "payments/portal"}, 409)
    marker = lab.stub.history[0]["description"]
    lab.stub.history[0]["description"] = "another release"
    assert lab.post(path + "/reconcile", {})["status"] == "unknown"
    lab.stub.history[0]["description"] = marker
    assert lab.post(path + "/reconcile", {})["status"] == "succeeded"
    assert lab.stub.writes == ["install"]
