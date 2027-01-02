"""Optional Linux integration: HELM_BIN=/opt/helm python tests/helm_native_offline.py (no cluster)."""
from hashlib import sha256
import os
from pathlib import Path
import subprocess
import tempfile

from src.config import Settings
from src.services.helm_native_catalog import Change, Target
from src.services.helm_native_cli import Helm, guard
from src.services.helm_native_plan import inspect, manifest_hash


def run(root: Path) -> None:
    helm = os.environ["HELM_BIN"]
    source = root / "portal"
    (source / "templates").mkdir(parents=True)
    (source / "Chart.yaml").write_text("apiVersion: v2\nname: portal\nversion: 1.0.0\n")
    (source / "templates" / "configmap.yaml").write_text(
        "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  namespace: {{ .Release.Namespace }}\n"
        "  name: {{ .Release.Name }}\ndata:\n  color: {{ .Values.color | quote }}\n",
    )
    subprocess.run([helm, "package", str(source)], check=True, timeout=10, cwd=root)
    package = root / "portal-1.0.0.tgz"
    identity = root / "agent"
    identity.mkdir()
    (identity / "ca.crt").write_text("offline-only")
    target = Target(id="portal", release="portal", chart="portal", cluster_id="offline", identity="agent",
                    endpoint="https://192.0.2.20:6443", namespace="payments",
                    namespace_uid="00000000-0000-0000-0000-000000000001",
                    versions=[dict(version="1.0.0", digest="sha256:" + sha256(package.read_bytes()).hexdigest(),
                                   file=package.name)])
    settings = Settings(kubernetes_helm_binary=helm, kubernetes_delivery_root=str(root), _env_file=None)
    for mode in ("install", "upgrade"):
        folder = root / mode
        folder.mkdir()
        cli = Helm(settings, target, folder)
        change = Change(mode=mode, target="portal", expected_revision=1, version="1.0.0", values="color: blue")
        manifest = cli.render(change)
        assert b'color: "blue"' in manifest and inspect(manifest, "payments")[0]["name"] == "portal"
        args = ["template", "portal", "./chart.tgz", "-f", "values.json", *guard(manifest_hash(manifest))]
        assert cli.run(folder, args) == manifest
        try:
            cli.run(folder, args + ["--set", "color=green"])
        except subprocess.CalledProcessError:
            print(f"{mode}: local render and exact post-renderer guard OK")
        else:
            raise AssertionError("changed manifest accepted")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="qa-helm-") as directory:
        run(Path(directory))
