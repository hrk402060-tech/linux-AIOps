"""Install one standalone Linux host or render offline multi-node manifests."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile

# The package's exact file list must stay unchanged even when -B is omitted.
if __name__ == "__main__":
    sys.dont_write_bytecode = True

try:
    import management_ha as ha
    import management_install as station
    from management_backup import publish
    from management_ha_images import bases
except ImportError as exc:
    if __name__ != "__main__":
        raise
    raise SystemExit("Incomplete installation package.") from exc


class SetupParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        self.print_usage(sys.stderr)
        self.exit(2, "Invalid or missing setup options. See --help for the selected mode.\n")


def options(argv: list[str]) -> argparse.Namespace:
    parser = SetupParser(description=__doc__, allow_abbrev=False)
    modes = parser.add_subparsers(dest="mode", required=True)
    single = modes.add_parser("single", help="Install a fresh Linux host.", allow_abbrev=False)
    single.add_argument("--home", type=Path, required=True, help="New absolute installation directory.")
    single.add_argument("--bind", default="127.0.0.1", help="Local IPv4 address (default: 127.0.0.1).")
    single.add_argument("--port", type=int, default=18088, help="Local port 1024-65535 (default: 18088).")
    single.add_argument("--api-replicas", type=int, choices=(1, 2), default=2, help="Default: 2.")
    multi = modes.add_parser("multi", help="Render manifests only; never deploy.", allow_abbrev=False)
    multi.add_argument("--config", type=Path, required=True, help="Absolute path to a HA site JSON file.")
    multi.add_argument("--output", type=Path, required=True, help="New absolute manifest directory.")
    for command in (single, multi):
        command.add_argument("--check", action="store_true", help="Validate offline only. No resources created.")
    flags = [token.partition("=")[0] for token in argv if token.startswith("--")]
    if len(set(flags)) != len(flags):
        parser.error("duplicate option")
    return parser.parse_args(argv)


def external(path: Path, *, new: bool) -> None:
    if (not path.is_absolute() or path.resolve() != path or path.is_relative_to(station.BUNDLE)
            or not path.parent.is_dir() or any(c in str(path) for c in ',\r\n"')):
        raise ValueError("expected a clean absolute path outside the package")
    if new and os.path.lexists(path):
        raise ValueError("destination already exists")


def read_object(path: Path, limit: int) -> dict:
    if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1 or path.stat().st_size >= limit:
        raise ValueError("unexpected file type or size")
    with path.open("rb") as stream:
        data = stream.read(limit)
    if len(data) >= limit:
        raise ValueError("file too large")
    value = json.loads(data, object_pairs_hook=ha.unique)
    if not isinstance(value, dict):
        raise ValueError("expected a JSON object")
    return value


def verify_package() -> None:
    root = station.BUNDLE
    files = read_object(root / "files.json", 8 * 1024**2)
    required = {"images.json", "images.tar", "empty.dump", "gateway.template", "gateway-pair.template",
                "app/src/management_app.py", "web/management.html", "sdk/uvicorn/__init__.py",
                "scripts/management_setup.py", "scripts/management_install.py", "scripts/management_ha.py",
                "scripts/management_runtime.py", "scripts/management_backup.py", "scripts/management_ha_images.py"}
    if not required.issubset(files):
        raise ValueError("missing package components")
    station.verify_files(root)
    read_object(root / "images.json", 16384)
    bases(root)
    with (root / "empty.dump").open("rb") as source:
        if source.read(5) != b"PGDMP":
            raise ValueError("invalid schema archive")


def local_engine() -> None:
    if sys.platform != "linux" or os.geteuid() != 0:
        raise RuntimeError("Linux administrator required")
    if os.environ.get("DOCKER_HOST") and not os.environ["DOCKER_HOST"].startswith("unix:///"):
        raise RuntimeError("remote Docker not supported")
    endpoint = station.docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    if not endpoint.startswith("unix:///"):
        raise RuntimeError("local Docker socket required")


def single(args: argparse.Namespace) -> dict:
    external(args.home, new=True)
    origin = station.origin(args.bind, args.port)
    if args.bind == "255.255.255.255":
        raise ValueError("invalid broadcast address")
    result = {"mode": "single", "status": "checked", "origin": origin, "replicas": args.api_replicas}
    if args.check:
        return result
    local_engine()
    state = station.install(args.home, args.bind, args.port, args.api_replicas)
    if state["phase"] != "ready":
        raise RuntimeError("installation not ready")
    return {**result, "status": "installed", "phase": state["phase"], "active": state["active"], "id": state["id"]}


def write_manifests(output: Path, files: dict[str, bytes]) -> None:
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp)
        for name, content in files.items():
            with (stage / name).open("xb") as out:
                out.write(content)
                out.flush()
                os.fsync(out.fileno())
            if (stage / name).read_bytes() != content:
                raise OSError("manifest verification failed")
        publish(stage, output)


def multi(args: argparse.Namespace) -> dict:
    external(args.config, new=False)
    external(args.output, new=True)
    site = read_object(args.config, 16384)
    files = ha.generate(site)
    if not args.check:
        write_manifests(args.output, files)
    return {"mode": "multi", "status": "checked" if args.check else "rendered", "deployed": False,
            "database": site["database"]["mode"],
            "sha256": {name: hashlib.sha256(content).hexdigest() for name, content in files.items()}}


def main(argv: list[str] | None = None) -> int:
    args = options(sys.argv[1:] if argv is None else argv)
    stage = "package verification"
    try:
        verify_package()
        stage = "single-host setup" if args.mode == "single" else "multi-node configuration"
        result = single(args) if args.mode == "single" else multi(args)
    except (ValueError, RuntimeError, OSError, TypeError, KeyError, AttributeError, EOFError,
            OverflowError, tarfile.TarError, subprocess.TimeoutExpired) as exc:
        # Config, Docker and filesystem errors may echo untrusted values.
        print(f"Management {stage} failed ({type(exc).__name__}). See docs/management-setup.md.",
              file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    os.umask(0o077)
    sys.exit(main())
