"""Build a self-contained Linux shell installer or its standalone ZIP runtime."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tarfile
import tempfile
from typing import BinaryIO
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
GUIDE = b'<!doctype html><meta charset=utf-8><meta http-equiv=refresh content="0;url=../../index.html">'
LAUNCHER = ("index.html", "__main__.py", "setup.py", "install_media.py")


def ensure(valid: object, message: str) -> None:
    if not valid:
        raise ValueError(message)


def checksum(file: Path) -> str:
    with file.open("rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


def encoded(data: dict) -> bytes:
    return (json.dumps(data, sort_keys=True, indent=2) + "\n").encode()


def member(key: str) -> ZipInfo:
    ensure(not set("\\:\0").intersection(key) and key.isprintable()
           and all(p not in ("", ".", "..") for p in key.split("/")), "unsafe path in input")
    entry = ZipInfo(key)
    entry.create_system = 3
    entry.external_attr = 0o100644 << 16
    entry.compress_type = ZIP_STORED if key.endswith("/images.tar") else ZIP_DEFLATED
    return entry


def transfer(output: ZipFile, key: str, src: BinaryIO) -> str:
    digest = hashlib.sha256()
    with output.open(member(key), "w") as dest:
        while block := src.read(1024**2):
            digest.update(block)
            dest.write(block)
    return digest.hexdigest()


def include(output: ZipFile, edition: str, path: Path) -> str:
    pin = path.with_name(path.name + ".sha256")
    ensure(path.is_file() and not path.is_symlink() and not pin.is_symlink()
           and pin.read_text(encoding="ascii").split() == [checksum(path), path.name], "release digest mismatch")
    prefix = f"runtime/{edition}/"
    hashes: dict[str, str] = {}
    seen: set[str] = set()
    manifest = None
    with tarfile.open(path, "r|gz", bufsize=1024**2) as tar:
        for row in tar:
            name = row.name
            ensure(row.isfile() and name not in seen and len(seen) < 4096, "invalid input inventory")
            seen.add(name)
            data = tar.extractfile(row)
            if data is None:
                raise ValueError("missing file data")
            if name == "files.json":
                ensure(row.size <= 1024**2, "oversized manifest")
                manifest = json.load(data)
            elif name == "setup.html":
                hashes[name] = hashlib.file_digest(data, "sha256").hexdigest()
            else:
                hashes[name] = transfer(output, prefix + name, data)
    ensure(manifest == hashes and {"setup.html", "images.tar", f"scripts/{edition}_setup.py"} <= seen,
           "input files do not match release")
    output.writestr(member(prefix + "setup.html"), GUIDE)
    hashes["setup.html"] = hashlib.sha256(GUIDE).hexdigest()
    raw = encoded(hashes)
    output.writestr(member(prefix + "files.json"), raw)
    return hashlib.sha256(raw).hexdigest()


def write_archive(inputs: dict[str, Path], path: Path, revision: str) -> None:
    with ZipFile(path, "x", compression=ZIP_DEFLATED) as archive:
        for name in LAUNCHER:
            archive.writestr(member(name), (ROOT / "deploy/unified" / name).read_bytes())
        for file in ("docs/unified-setup.md", "docs/continuity-volume.md", "docs/continuity.md",
                     "docs/cluster-cold-recovery.md", "docs/continuity-observe.md",
                     "scripts/continuity_contract.py", "scripts/continuity_volume.py",
                     "scripts/continuity_volume_media.py", "scripts/postgres_restore_drill.py"):
            archive.writestr(member(file), (ROOT / file).read_bytes())
        manifests = {key: include(archive, key, inputs[key]) for key in ("platform", "management")}
        archive.writestr(member("release.json"), encoded({"revision": revision, "manifests": manifests}))


def shell_installer(archive: Path, target: Path) -> None:
    template = (ROOT / "deploy/unified/launcher.sh").read_text(encoding="utf-8").rstrip() + "\n"
    template = template.replace("@SIZE@", str(archive.stat().st_size)).replace("@SHA256@", checksum(archive))
    ensure(template.count("@START@") == 1 and template.startswith("#!/bin/bash\n"), "invalid shell header")
    # tail -c +N counts bytes from one; the header contains multi-byte prompts.
    start = 1
    while True:
        header = template.replace("@START@", str(start)).encode("utf-8")
        if len(header) + 1 == start:
            break
        start = len(header) + 1
    with target.open("xb") as output, archive.open("rb") as src:
        output.write(header)
        shutil.copyfileobj(src, output, 1024**2)


def build(inputs: dict[str, Path], target: Path, revision: str) -> str:
    sidecar = target.with_name(target.name + ".sha256")
    ensure(target.suffix in {".sh", ".zip"} and re.fullmatch("[0-9a-f]{40}", revision), "invalid output or revision")
    if os.path.lexists(sidecar) or os.path.lexists(target):
        raise FileExistsError(target)
    with tempfile.TemporaryDirectory(dir=target.parent) as staging:
        path = Path(staging) / target.name
        if target.suffix == ".sh":
            runtime = Path(staging) / "runtime.zip"
            write_archive(inputs, runtime, revision)
            shell_installer(runtime, path)
        else:
            write_archive(inputs, path, revision)
        digest = checksum(path)
        with ZipFile(path) as archive:
            ensure(archive.testzip() is None, "ZIP readback failed")
        with path.open("rb") as src, target.open("xb") as output:
            shutil.copyfileobj(src, output, 1024**2)
        ensure(checksum(target) == digest, "published ZIP changed")
        if target.suffix == ".sh":
            target.chmod(0o755)
        with sidecar.open("x", encoding="ascii", newline="\n") as proof:
            proof.write(f"{digest}  {target.name}\n")
    return digest


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for flag in ("platform", "management", "output"):
        cli.add_argument("--" + flag, type=Path, required=True)
    cli.add_argument("--revision", required=True)
    args = cli.parse_args()
    print(build({"platform": args.platform, "management": args.management}, args.output, args.revision))
