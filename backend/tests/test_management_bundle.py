import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tarfile

import pytest

spec = importlib.util.spec_from_file_location(
    "builder", Path(__file__).resolve().parents[2] / "scripts/build_management_bundle.py"
)
assert spec and spec.loader
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


def fake_images(path: Path, tagged: bool = False) -> dict[str, str]:
    entries, ids, blobs = [], {}, {}
    for name, cmd in (("db", "postgres"), ("api", "python3"), ("web", "nginx")):
        raw = json.dumps({"os": "linux", "architecture": "amd64", "config": {"Cmd": [cmd]}}).encode()
        sha = hashlib.sha256(raw).hexdigest()
        config = "blobs/sha256/" + sha
        blobs[config] = raw
        entries.append({"Config": config, "RepoTags": ["x:old"] if tagged else None, "Layers": []})
        ids[name] = "sha256:" + sha
    blobs["manifest.json"] = json.dumps(entries).encode()
    with tarfile.open(path, "w") as tar:
        for key, data in blobs.items():
            info = tarfile.TarInfo(key)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return ids


def test_read_actual_config_and_reject_tags(tmp_path: Path) -> None:
    images = tmp_path / "images.tar"
    expected = fake_images(images)
    assert builder.image_ids(images) == expected
    fake_images(images, tagged=True)
    with pytest.raises(ValueError, match="tag"):
        builder.image_ids(images)


def test_setup_guide_and_commands_are_covered_by_the_archive_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    images = tmp_path / "images.tar"
    fake_images(images)
    schema = tmp_path / "empty.dump"
    schema.write_bytes(b"PGDMP" + bytes(10))
    (tmp_path / "management.html").write_text("<main>management</main>", encoding="utf8")
    monkeypatch.setattr(builder, "SDK", [])
    package = tmp_path / "management.tar.gz"
    builder.write_bundle(builder.collect(tmp_path, tmp_path, images, schema), package)
    expected = {"setup.html": "deploy/management/setup.html",
                "scripts/management_setup.py": "scripts/management_setup.py",
                "docs/management-setup.md": "docs/management-setup.md"}
    with tarfile.open(package) as archive:
        files = json.load(archive.extractfile("files.json"))
        assert set(expected) <= set(files)
        assert "deploy/management/setup.html" not in files and "web/setup.html" not in files
        for name, source in expected.items():
            data = (builder.ROOT / source).read_bytes()
            assert archive.extractfile(name).read() == data
            assert files[name] == hashlib.sha256(data).hexdigest()


def test_web_only_reachable_local_assets(tmp_path: Path) -> None:
    (tmp_path / "assets").mkdir()
    (tmp_path / "management.html").write_text('<script src="/assets/app.js"></script>')
    (tmp_path / "assets/app.js").write_text('import("./next.js");import "./style.css";')
    (tmp_path / "assets/next.js").write_text("export default 1")
    (tmp_path / "assets/style.css").write_text('body{color:red}')
    (tmp_path / "other.js").write_text("unrelated")
    assert set(builder.web_files(tmp_path)) == {"web/management.html", "web/assets/app.js",
                                               "web/assets/next.js", "web/assets/style.css"}
    (tmp_path / "assets/app.js").write_text('import "../../outside.js"')
    with pytest.raises(ValueError):
        builder.web_files(tmp_path)


def test_reproducible_exact_manifest(tmp_path: Path) -> None:
    source = tmp_path / "data"
    source.write_bytes(b"content")
    files = {"docs/guide.md": source, "image.json": b"[]"}
    first, second = tmp_path / "a.tar.gz", tmp_path / "b.tar.gz"
    builder.write_bundle(files, first)
    builder.write_bundle(dict(reversed(files.items())), second)
    assert first.read_bytes() == second.read_bytes()
    assert (tmp_path / "a.tar.gz.sha256").read_text() == hashlib.sha256(first.read_bytes()).hexdigest() + "  a.tar.gz\n"
    with tarfile.open(first) as package:
        assert set(package.getnames()) == set(files) | {"files.json"}
        assert json.load(package.extractfile("files.json")) == {
            name: hashlib.sha256(package.extractfile(name).read()).hexdigest() for name in files
        }
    with pytest.raises(ValueError):
        builder.write_bundle({"../outside": b""}, tmp_path / "bad.tar.gz")


def test_sdk_excludes_developer_files_and_keeps_native_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(builder, "SDK", ["psycopg_binary"])
    runtime = ["psycopg_binary/__init__.py", "psycopg_binary/pq.so", "psycopg_binary.libs/libpq.so.5",
               "psycopg_binary-3.2.dist-info/METADATA"]
    for item in [*runtime, "pytest/__init__.py", "psycopg_binary/tests/unit.py",
                 "psycopg_binary/__pycache__/mod.pyc", "psycopg_binary/pytest_plugin.py",
                 "psycopg_binary/mypy/plugin.py", "psycopg_binary/testclient.py"]:
        path = tmp_path / item
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(b"fixture")
    assert set(builder.sdk_files(tmp_path)) == {"sdk/" + name for name in runtime}
