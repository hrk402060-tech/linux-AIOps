"""Build a reproducible, self-contained Linux management installer from offline inputs."""
import argparse
import gzip
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
import tarfile
import tempfile
from typing import BinaryIO

ROOT = Path(__file__).resolve().parents[1]
SDK = """
annotated_types anyio argon2_cffi argon2_cffi_bindings cffi click cryptography fastapi
greenlet h11 idna psycopg psycopg_binary pwdlib pycparser pydantic pydantic_core
pydantic_settings python_dotenv sqlalchemy starlette typing_extensions typing_inspection
tzdata uvicorn
""".split()
MODULES = {"argon2_cffi": "argon2", "argon2_cffi_bindings": "_argon2_cffi_bindings",
           "python_dotenv": "dotenv", "typing_extensions": "typing_extensions.py"}
EXCLUDE = {"__pycache__", "testing", "tests", "test", "pytest_plugin.py", "mypy", "mypy.py",
           "testing.py", "testclient.py", "direct_url.json"}
COMMANDS = {"python3": "api", "nginx": "web", "postgres": "db"}
STATIC = [f"scripts/management_{name}.py" for name in ("install", "runtime", "recovery", "backup")]
STATIC += ["docs/management-install.md", "docs/management-backup.md"]
STATIC += ["scripts/management_setup.py", "docs/management-setup.md"]
STATIC += ["scripts/management_exchange.py", "scripts/management_media.py", "scripts/management_transfer.py",
           "docs/management-transfer.md"]
STATIC += ["scripts/continuity.py", "scripts/continuity_contract.py",
           "docs/continuity.md", "docs/cluster-cold-recovery.md"]
STATIC += ["scripts/continuity_observe.py", "scripts/continuity_observe_objects.py",
           "docs/continuity-observe.md", "scripts/management_pg_drill.py",
           "scripts/management_pg_lab.py", "docs/management-pg-drill.md"]
STATIC += ["scripts/management_ha.py", "scripts/management_ha_bootstrap.py",
           "scripts/management_ha_images.py", "docs/management-ha.md"]
STATIC += ["deploy/management/ha/" + n for n in ("Dockerfile.api", "Dockerfile.web", "Dockerfile.init", "nginx.conf")]
FileMap = dict[str, Path | bytes]


def valid(path: str) -> str:
    if (not path or path.startswith("/") or "\\" in path or ":" in path or "\x00" in path
            or any(part in {"", "..", "."} for part in path.split("/"))):
        raise ValueError(f"invalid relative filename: {path}")
    return path


def regular(root: Path, path: str) -> Path:
    file = root / valid(path)
    if not file.is_file() or file.resolve() != root.resolve() / path:
        raise ValueError(f"missing or linked input: {path}")
    return file


def member(archive: tarfile.TarFile, name: str) -> bytes:
    info = archive.getmember(valid(name))
    if not info.isfile() or info.size > 4_000_000:
        raise ValueError("invalid image metadata")
    stream = archive.extractfile(info)
    assert stream is not None
    return stream.read()


def image_ids(path: Path) -> dict[str, str]:
    mapping: dict[str, str] = {}
    with tarfile.open(path, "r:") as archive:
        names = archive.getnames()
        if len(names) != len(set(names)) or "repositories" in names:
            raise ValueError("duplicate members or repository tags")
        if "index.json" in names:
            index = json.loads(member(archive, "index.json"))
            for desc in index["manifests"]:
                tags = desc.get("annotations", {})
                if "io.containerd.image.name" in tags or "org.opencontainers.image.ref.name" in tags:
                    raise ValueError("image index contains tags")
        for record in json.loads(member(archive, "manifest.json")):
            if record.get("RepoTags"):
                raise ValueError("tagged images not allowed")
            path_in_tar = record["Config"]
            raw = member(archive, path_in_tar)
            digest = hashlib.sha256(raw).hexdigest()
            if path_in_tar not in {"blobs/sha256/" + digest, digest + ".json"}:
                raise ValueError("image config digest mismatch")
            config = json.loads(raw)
            if config["os"] != "linux" or config["architecture"] != "amd64":
                raise ValueError("expected a Linux amd64 image")
            key = COMMANDS.get(config["config"]["Cmd"][0])
            if not key or key in mapping or any(not archive.getmember(valid(p)).isfile() for p in record["Layers"]):
                raise ValueError("unexpected or duplicate image")
            mapping[key] = "sha256:" + digest
    if set(mapping) != {"api", "db", "web"}:
        raise ValueError("incomplete image set")
    return mapping


def web_files(root: Path) -> FileMap:
    files: FileMap = {}
    pending = ["management.html"]
    while pending:
        name = pending.pop()
        key = "web/" + name
        if key in files:
            continue
        asset = regular(root, name)
        files[key] = asset
        text = asset.read_text(encoding="utf8")
        for match in re.finditer(r"""["'`]([^"'`\s]+?\.(?:js|css))(?:[?#][^"'`\s]*)?["'`]""", text):
            ref = match[1]
            if ref.startswith(("/", "assets/")):
                child = ref.removeprefix("/")
            else:
                child = str(PurePosixPath(name).parent / ref)
            pending.append(valid(child))
    return files


def sdk_files(root: Path) -> FileMap:
    files: FileMap = {}
    for package in SDK:
        infos = list(root.glob(f"{package}-[0-9]*.dist-info"))
        if len(infos) != 1:
            raise ValueError(f"need exactly one SDK distribution: {package}")
        info = infos[0].name
        roots = [root / info, root / MODULES.get(package, package)]
        if package == "psycopg_binary":
            roots.append(root / "psycopg_binary.libs")
        if package == "cffi":
            backend, = root.glob("_cffi_backend.*.so")
            roots.append(backend)
        for directory in roots:
            before = len(files)
            for file in directory.rglob("*") if directory.is_dir() else [directory]:
                name = file.relative_to(root).as_posix()
                parts = PurePosixPath(name).parts
                if file.is_dir() or EXCLUDE.intersection(parts):
                    continue
                if name.endswith((".pyc", ".pyo", ".pyi")) or parts[-1].startswith("test_"):
                    continue
                if not (parts[0] in {info, "tzdata"} or name.endswith(".py") or ".so" in parts[-1]):
                    continue
                files["sdk/" + name] = regular(root, name)
            if len(files) == before:
                raise ValueError(f"missing SDK runtime: {directory.name}")
        if "sdk/" + info + "/METADATA" not in files:
            raise ValueError(f"missing SDK metadata: {package}")
    return files


def encode(data: dict[str, str]) -> bytes:
    return (json.dumps(data, indent=2, sort_keys=True) + "\n").encode()


def add(tar: tarfile.TarFile, key: str, source: bytes | Path) -> str:
    info = tarfile.TarInfo(valid(key))
    stream: BinaryIO
    with (source.open("rb") if isinstance(source, Path) else io.BytesIO(source)) as stream:
        info.size = stream.seek(0, io.SEEK_END)
        stream.seek(0)
        sha = hashlib.file_digest(stream, "sha256").hexdigest()
        stream.seek(0)
        tar.addfile(info, stream)
        return sha


def write_bundle(files: FileMap, output: Path) -> str:
    checksum = output.with_name(output.name + ".sha256")
    if not output.name.endswith(".tar.gz") or "files.json" in files:
        raise ValueError("invalid output or reserved member")
    if os.path.lexists(output) or os.path.lexists(checksum):
        raise ValueError("output already exists")
    with tempfile.TemporaryDirectory(dir=output.parent) as stage:
        package = Path(stage) / output.name
        with package.open("xb") as temp, gzip.GzipFile("", "wb", 2, temp, mtime=0) as compressed:
            with tarfile.open(mode="w|", fileobj=compressed, bufsize=1024 * 1024) as tar:
                manifest = {name: add(tar, name, files[name]) for name in sorted(files)}
                add(tar, "files.json", encode(manifest))
        with package.open("rb") as result:
            digest = hashlib.file_digest(result, "sha256").hexdigest()
        sidecar = Path(stage) / checksum.name
        sidecar.write_bytes(f"{digest}  {output.name}\n".encode())
        package.rename(output)
        sidecar.rename(checksum)
    return digest


def collect(sdk: Path, web: Path, images: Path, schema: Path) -> FileMap:
    with schema.open("rb") as dump:
        if dump.read(5) != b"PGDMP":
            raise ValueError("invalid PostgreSQL schema archive")
    files: FileMap = {"images.tar": images, "empty.dump": schema, "images.json": encode(image_ids(images)),
                      "setup.html": regular(ROOT, "deploy/management/setup.html"),
                      "gateway-pair.template": regular(ROOT, "deploy/management/gateway-pair.template"),
                      "gateway.template": regular(ROOT, "deploy/management/gateway.template")}
    names = regular(ROOT, "backend/management-files.txt").read_text(encoding="utf8").splitlines()
    if len(set(names)) != 36 or len(names) != 36 or not all(n.endswith(".py") for n in names):
        raise ValueError("expected the 36 management modules")
    for name in names:
        files["app/src/" + name] = regular(ROOT / "backend/src", name)
    files.update(web_files(web))
    files.update(sdk_files(sdk))
    files.update((name, regular(ROOT, name)) for name in STATIC)
    return files


def main() -> int:
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for option in ("sdk", "web", "images", "schema", "output"):
        cli.add_argument("--" + option, type=Path, required=True)
    args = cli.parse_args()
    try:
        files = collect(args.sdk, args.web, args.images, args.schema)
        digest = write_bundle(files, args.output)
        print(json.dumps({"sha256": digest, "files": len(files) + 1}))
        return 0
    except (OSError, KeyError, IndexError, TypeError, ValueError, tarfile.TarError) as exc:
        print(f"Bundle build failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
