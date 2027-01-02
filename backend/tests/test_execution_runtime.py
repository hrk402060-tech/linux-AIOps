from hashlib import sha256
import os
from pathlib import Path

import pytest

from src import config


def test_runtime_preserves_explicit_helm(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KUBERNETES_HELM_BINARY", "/opt/site/bin/helm")
    assert config.Settings(_env_file=None).kubernetes_helm_binary == "/opt/site/bin/helm"


@pytest.mark.skipif(os.name != "posix", reason="Linux runtime file ownership")
def test_runtime_uses_only_verified_helm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tmp_path.chmod(0o755)
    tool = tmp_path / "helm"
    tool.write_bytes(b"fixture")
    tool.chmod(0o555)
    monkeypatch.setattr(config, "RUNTIME_HELM", tool)
    monkeypatch.setattr(config, "HELM_DIGEST", sha256(b"fixture").hexdigest())
    monkeypatch.setenv("KUBERNETES_HELM_BINARY", "helm")
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    expected = str(tool) if os.geteuid() == 0 else "helm"
    assert config.Settings(_env_file=None).kubernetes_helm_binary == expected
    tool.chmod(0o777)
    assert config.Settings(_env_file=None).kubernetes_helm_binary == "helm"
    tool.write_bytes(b"other")
    tool.chmod(0o555)
    assert config.Settings(_env_file=None).kubernetes_helm_binary == "helm"
