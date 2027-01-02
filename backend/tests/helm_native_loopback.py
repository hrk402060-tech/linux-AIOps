"""A loopback, empty synthetic Kubernetes API in a network-disabled container."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tempfile
from threading import Thread
from urllib.parse import urlsplit, parse_qs
from uuid import uuid4
import hashlib
from base64 import b64encode
from collections import defaultdict
from io import BytesIO
import os
import subprocess
from typing import Any

from src.config import Settings
from src.services.helm_native_catalog import Change, Target
from src.services.helm_native_cli import Helm
from src.services.helm_native_plan import confirmed, prepare


def fields(raw: bytes) -> dict[int, list[bytes]]:
    """Only decode the two protobuf wire types in the synthetic Helm 3 Secret fixture."""
    buf = BytesIO(raw)
    result = defaultdict(list)

    def varint() -> int:
        number = 0
        for shift in range(0, 70, 7):
            value = buf.read(1)[0]
            number |= (value & 127) << shift
            if value < 128:
                return number
        raise ValueError

    while buf.tell() < len(raw):
        tag = varint()
        if tag & 7 == 0:
            varint()
        else:
            assert tag & 7 == 2
            result[tag >> 3].append(buf.read(varint()))
    return result


def secret(raw: bytes) -> dict[str, Any]:
    assert raw[:4] == b"k8s\x00"
    doc = fields(fields(raw[4:])[2][0])
    metadata = fields(doc[1][0])
    labels = [fields(item) for item in metadata[11]]
    body = [fields(item) for item in doc[2]]
    return dict(kind="Secret", apiVersion="v1", type=doc[3][0].decode(),
                metadata=dict(name=metadata[1][0].decode(), namespace="payments",
                              labels={item[1][0].decode(): item[2][0].decode() for item in labels}),
                data={item[1][0].decode(): b64encode(item[2][0]).decode() for item in body})


class API(BaseHTTPRequestHandler):
    resources: dict[str, dict[str, Any]] = {}

    def log_message(self, *args: object) -> None:
        return

    def answer(self, body: dict[str, Any], status: int = 200) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        path = url.path
        if path == "/version":
            self.answer(dict(major="1", minor="31", gitVersion="v1.31.2", platform="linux/amd64"))
        elif path == "/api":
            self.answer(dict(kind="APIVersions", apiVersion="v1", versions=["v1"]))
        elif path == "/apis":
            self.answer(dict(kind="APIGroupList", apiVersion="v1", groups=[]))
        elif path == "/api/v1":
            self.answer(dict(groupVersion="v1", kind="APIResourceList", apiVersion="v1", resources=[
                dict(name=kind.lower() + "s", kind=kind, namespaced=True, verbs=["get", "create", "update", "list"])
                for kind in ["ConfigMap", "Secret"]]))
        elif path.startswith("/openapi/v2"):
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif path.endswith("/secrets"):
            selectors = parse_qs(url.query).get("labelSelector", [""])[0]
            labels = dict(item.split("=") for item in selectors.split(",") if "=" in item)
            items = [value for key, value in self.resources.items() if key.startswith(path + "/")
                     and all(value["metadata"]["labels"].get(k) == v for k, v in labels.items())]
            self.answer(dict(kind="SecretList", apiVersion="v1", items=items))
        elif path in self.resources:
            self.answer(self.resources[path])
        else:
            self.answer(dict(kind="Status", apiVersion="v1", code=404, status="Failure", reason="NotFound"), 404)

    def store(self) -> None:
        path = urlsplit(self.path).path
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        print(self.command, path, self.headers.get("Content-Type"))
        data = secret(raw) if raw.startswith(b"k8s\x00") else json.loads(raw)
        if self.command == "POST":
            path += "/" + data["metadata"]["name"]
            data["metadata"]["uid"] = str(uuid4())
        if self.command == "PATCH":
            src = self.resources[path]
            for name, fields in data.items():
                src[name].update(fields)
            data = src
        data["metadata"]["resourceVersion"] = str(int(data["metadata"].get("resourceVersion", "0")) + 1)
        self.resources[path] = data
        self.answer(data, 201 if self.command == "POST" else 200)

    do_POST = do_PUT = do_PATCH = store

    def do_DELETE(self) -> None:
        path = urlsplit(self.path).path
        print(self.command, path)
        self.answer(self.resources.pop(path))


def package(root: Path, version: str) -> dict[str, str]:
    source = root / "portal"
    (source / "templates").mkdir(parents=True, exist_ok=True)
    (source / "Chart.yaml").write_text(f"apiVersion: v2\nname: portal\nversion: {version}\n")
    (source / "templates" / "configmap.yaml").write_text(
        "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  namespace: {{ .Release.Namespace }}\n"
        "  name: {{ .Release.Name }}\ndata:\n  color: {{ .Values.color | quote }}\n",
    )
    subprocess.run([os.environ["HELM_BIN"], "package", str(source)], cwd=root, timeout=10, check=True)
    file = root / f"portal-{version}.tgz"
    return dict(version=version, digest="sha256:" + hashlib.sha256(file.read_bytes()).hexdigest(), file=file.name)


def run(root: Path, endpoint: str) -> None:
    (root / "agent").mkdir()
    (root / "agent" / "ca.crt").write_bytes(b"synthetic")
    target = Target(id="portal", release="portal", chart="portal", cluster_id="offline", identity="agent",
                    endpoint="https://192.0.2.20:6443", namespace="payments", namespace_uid=str(uuid4()),
                    versions=[package(root, version) for version in ("1.0.0", "2.0.0")])
    config = {
        "apiVersion": "v1", "kind": "Config", "current-context": "native",
        "clusters": [{"name": "target", "cluster": {"server": endpoint}}],
        "users": [{"name": "agent", "user": {}}],
        "contexts": [{"name": "native", "context": {"cluster": "target", "user": "agent",
                                                    "namespace": target.namespace}}],
    }
    settings = Settings(kubernetes_helm_binary=os.environ["HELM_BIN"], kubernetes_delivery_root=str(root), _env_file=None)
    records = {}
    for number, fields in enumerate([dict(mode="install", version="1.0.0", values="color: blue"),
                                    dict(mode="upgrade", version="2.0.0", values="color: green"),
                                    dict(mode="rollback", revision=1), dict(mode="uninstall")], 1):
        folder = root / str(number)
        folder.mkdir()
        (folder / "config").write_text(json.dumps(config))
        cli = Helm(settings, target, folder)
        change = Change(target="portal", expected_revision=1, **fields)
        plan = prepare(cli, change, records)
        operation = str(uuid4())
        cli.write(change, plan["manifest_digest"], operation)
        print(cli.history())
        assert confirmed(cli, plan, operation)
        records[number] = operation, plan
        if number < 4:
            assert API.resources["/api/v1/namespaces/payments/configmaps/portal"]["data"]["color"] == (
                "green" if number == 2 else "blue")
        else:
            assert not API.resources
        print("confirmed", change.mode)


if __name__ == "__main__":
    server = ThreadingHTTPServer(("127.0.0.1", 0), API)
    Thread(target=server.serve_forever, daemon=True).start()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            run(Path(tmp), f"http://127.0.0.1:{server.server_port}")
    finally:
        server.shutdown()
        server.server_close()
