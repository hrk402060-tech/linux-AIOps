"""Resolve and validate exactly one runtime from the same ZIP or its unpacked tree."""
from collections.abc import Iterator
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re
import stat
import tempfile
from zipfile import BadZipFile, ZipFile

LIMIT = 1024 * 1024
EDITIONS = ("platform", "management")


def require(condition: object) -> None:
    if not condition:
        raise ValueError("安装文件不完整或校验失败，请重新核对统一安装包。")


def unique(rows: list[tuple[str, str]]) -> dict[str, str]:
    require(len(rows) == len(dict(rows)))
    return dict(rows)


def inventory(edition: str, release: bytes, raw: bytes) -> dict[str, str]:
    require(edition in EDITIONS and len(release) <= LIMIT and len(raw) <= LIMIT)
    meta = json.loads(release, object_pairs_hook=unique)
    require(isinstance(meta, dict) and isinstance(meta.get("manifests"), dict))
    require(meta["manifests"].get(edition) == hashlib.sha256(raw).hexdigest())
    files = json.loads(raw, object_pairs_hook=unique)
    require(isinstance(files, dict) and len(files) <= 4096 and "files.json" not in files)
    require({"images.tar", f"scripts/{edition}_setup.py"} <= files.keys())
    for name, digest in files.items():
        require(all(part not in ("", ".", "..") for part in name.split("/")))
        require(not set("\\:\0").intersection(name) and name.isprintable())
        require(isinstance(digest, str) and re.fullmatch("[a-f0-9]{64}", digest))
    return files


def directory(root: Path, edition: str) -> Path:
    require(edition in EDITIONS)
    base = root / "runtime" / edition
    meta = root / "release.json"
    manifest = base / "files.json"
    require(base.resolve() == base)
    for f in (meta, manifest):
        require(f.is_file() and not f.is_symlink() and f.stat().st_size <= LIMIT)
    files = inventory(edition, meta.read_bytes(), manifest.read_bytes())
    found: set[str] = set()
    for item in base.rglob("*"):
        require(not item.is_symlink() and (item.is_file() or item.is_dir()))
        if item.is_file() and item != manifest:
            key = item.relative_to(base).as_posix()
            require(key in files and item.stat().st_nlink == 1)
            with item.open("rb") as stream:
                require(hashlib.file_digest(stream, "sha256").hexdigest() == files[key])
            found.add(key)
    require(found == files.keys())
    return base


def extract(archive: ZipFile, edition: str, folder: Path) -> None:
    require(edition in EDITIONS)
    prefix = "runtime/" + edition + "/"
    names = archive.namelist()
    require(len(names) == len(set(names)) and len(names) <= 10000)
    for item in archive.infolist():
        require(stat.S_IFMT(item.external_attr >> 16) in (0, stat.S_IFREG) and not item.flag_bits & 1)
    for key in ("release.json", prefix + "files.json"):
        require(key in names and archive.getinfo(key).file_size <= LIMIT)
    raw = archive.read(prefix + "files.json")
    files = inventory(edition, archive.read("release.json"), raw)
    require({n[len(prefix):] for n in names if n.startswith(prefix)} == set(files) | {"files.json"})
    require(sum(archive.getinfo(prefix + k).file_size for k in files) <= 1024 * LIMIT)
    (folder / "files.json").write_bytes(raw)
    for name, pin in files.items():
        dst = folder / name
        require(dst.resolve() == dst and dst.is_relative_to(folder))
        dst.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        with archive.open(prefix + name) as src, dst.open("xb") as out:
            while chunk := src.read(LIMIT):
                digest.update(chunk)
                out.write(chunk)
        require(digest.hexdigest() == pin)
        # The non-root database preflight container reads its script via a bind mount.
        if name == "scripts/platform_preflight.py":
            dst.chmod(0o644)


@contextmanager
def unpack(path: Path, edition: str) -> Iterator[Path]:
    with tempfile.TemporaryDirectory(prefix="ops-install-") as work:
        base = Path(work).resolve()
        try:
            with ZipFile(path) as archive:
                extract(archive, edition, base)
        except (BadZipFile, RecursionError, NotImplementedError) as exc:
            raise ValueError("无法读取安装包。") from exc
        yield base


@contextmanager
def selected(edition: str) -> Iterator[Path]:
    source = getattr(__loader__, "archive", None)
    if source:
        with unpack(Path(source), edition) as base:
            yield base
    else:
        yield directory(Path(__file__).resolve().parent, edition)
