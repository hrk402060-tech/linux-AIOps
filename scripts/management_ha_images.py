"""Build the three HA images from a verified offline bundle, never push them."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tarfile
from typing import Any

from management_install import verify_files

ROOT = Path(__file__).resolve().parents[1]


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def blob(source: tarfile.TarFile, key: str) -> bytes:
    if key != "index.json" and not re.fullmatch("sha256:[0-9a-f]{64}", key):
        raise ValueError("Unexpected OCI digest")
    name = key if key == "index.json" else "blobs/sha256/" + key[7:]
    member = source.getmember(name)
    if not member.isfile() or member.size > 4_000_000:
        raise ValueError("Unexpected OCI metadata")
    stream = source.extractfile(member)
    if not stream:
        raise ValueError("Missing image metadata")
    content = stream.read()
    if key != "index.json" and digest(content) != key[7:]:
        raise ValueError("OCI metadata mismatch")
    return content


def configs(source: tarfile.TarFile, descriptor: dict[str, Any], depth: int = 0) -> set[str]:
    if depth > 3:
        raise ValueError("Invalid OCI image depth")
    info = json.loads(blob(source, descriptor["digest"]))
    if "config" in info:
        identifier = info["config"]["digest"]
        config = json.loads(blob(source, identifier))
        return {identifier} if config["os"] == "linux" and config["architecture"] == "amd64" else set()
    result = set()
    for child in info["manifests"]:
        platform = child.get("platform", {})
        if platform.get("os") == "linux" and platform.get("architecture") == "amd64":
            result.update(configs(source, child, depth + 1))
    return result


def bases(root: Path) -> dict[str, set[str]]:
    ids = json.loads((root / "images.json").read_bytes())
    if set(ids) != {"api", "db", "web"} or len(set(ids.values())) != 3:
        raise ValueError("Unexpected base image set")
    result = {}
    for role, identifier in ids.items():
        if not re.fullmatch("sha256:[0-9a-f]{64}", identifier):
            raise ValueError("Invalid config ID")
        result[role] = {identifier}
    with tarfile.open(root / "images.tar", "r:") as images:
        if "index.json" in images.getnames():
            for desc in json.loads(blob(images, "index.json"))["manifests"]:
                matching = configs(images, desc)
                for role, identifier in ids.items():
                    if matching == {identifier}:
                        result[role].add(desc["digest"])
    return result


def docker(*args: str, timeout: int = 30) -> str:
    result = subprocess.run(["docker", *args], cwd=ROOT, capture_output=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"Docker {args[0]} failed")
    return result.stdout.decode().strip()


def build(root: Path) -> dict[str, str]:
    verify_files(root)
    source = bases(root)
    release = digest((root / "files.json").read_bytes())[:16]
    installed = set(docker("image", "ls", "--no-trunc", "-q").splitlines())
    tags = {role: f"local/management-ha:{role}-{release}" for role in ("api", "init", "web")}
    bases_tags = {role: f"local/management-base:{role}-{release}" for role in source}
    for role, candidates in source.items():
        if not candidates.intersection(installed):
            raise ValueError(f"Load images.tar first: {role}")
    for name in tags.values():
        if docker("image", "ls", "--no-trunc", "-q", name):
            raise ValueError("Output tag exists; use a clean offline builder")
    for role, candidates in source.items():
        tag = bases_tags[role]
        if not docker("image", "ls", "-q", tag):
            docker("image", "tag", sorted(candidates.intersection(installed))[0], tag)
        if docker("image", "inspect", "--format", "{{.Id}}", tag) not in candidates:
            raise ValueError("Base tag does not match verified offline input")
    for role, tag in tags.items():
        base = bases_tags["db" if role == "init" else role]
        docker("build", "--network=none", "--pull=false", "--platform=linux/amd64",
               "--build-arg", f"BASE={base}", "-f", f"deploy/management/ha/Dockerfile.{role}",
               "--tag", tag, ".", timeout=600)
    return tags


def main() -> int:
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("action", choices=["inspect", "build"])
    try:
        if cli.parse_args().action == "build":
            result = build(ROOT)
        else:
            verify_files(ROOT)
            result = {key: sorted(values) for key, values in bases(ROOT).items()}
        print(json.dumps(result, sort_keys=True))
    except (ValueError, OSError, KeyError, TypeError, RuntimeError, tarfile.TarError, subprocess.TimeoutExpired) as exc:
        print(f"Offline image operation stopped: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
