"""Offline only. Never opens a device or overwrites an existing destination."""
import argparse
import hashlib
import os
import shutil
import stat
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import BinaryIO, Iterator

from src.services.kubernetes_cold_inventory import Inventory, Media, Receipt


def _plain(path: Path) -> Path:
    path = path.absolute()
    if ".." in path.parts or path.resolve(strict=True) != path:
        raise ValueError("physical path required")
    return path


def _signature(info: os.stat_result) -> tuple[int, ...]:
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("only single-link regular files are accepted")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@contextmanager
def _open(path: Path, limit: int) -> Iterator[BinaryIO]:
    path = _plain(path)
    before = _signature(path.lstat())
    if not 0 < before[2] <= limit:
        raise ValueError("unexpected file size")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        opened = _signature(os.fstat(stream.fileno()))
        # Windows lstat and fstat may use different definitions of ctime.
        if before[:4] != opened[:4]:
            raise ValueError("file changed before open")
        yield stream
        if opened != _signature(os.fstat(stream.fileno())) or before != _signature(path.lstat()):
            raise ValueError("file changed during verification")


def read_small(path: Path, limit: int) -> bytes:
    with _open(path, limit) as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("metadata too large")
    return raw


def _output(path: Path) -> BinaryIO:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    return os.fdopen(os.open(path, flags, 0o600), "wb")


def _persist(stream: BinaryIO) -> None:
    stream.flush()
    os.fsync(stream.fileno())


def _sync(directory: Path) -> None:
    if hasattr(os, "O_DIRECTORY"):
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _transfer(path: Path, item: Media, out: BinaryIO | None) -> None:
    digest = hashlib.sha256()
    with _open(path, item.size) as source:
        remaining = item.size
        while remaining:
            block = source.read(min(4 * 1024 * 1024, remaining))
            if not block:
                raise ValueError("truncated media")
            digest.update(block)
            if out is not None:
                out.write(block)
            remaining -= len(block)
        if digest.hexdigest() != item.sha256 or source.read(1):
            raise ValueError("media integrity mismatch")


def _snapshot(directory: Path, inventory: Inventory) -> dict[str, tuple[int, ...]]:
    _plain(directory)
    actual = {p.name: _signature(p.lstat()) for p in directory.iterdir()}
    expected = {m.id + ".img": m.size for m in inventory.media}
    if {name: s[2] for name, s in actual.items()} != expected:
        raise ValueError("media does not match approved inventory")
    return actual


def _check(directory: Path, inventory: Inventory) -> None:
    before = _snapshot(directory, inventory)
    for item in inventory.media:
        _transfer(directory / (item.id + ".img"), item, None)
    if before != _snapshot(directory, inventory):
        raise ValueError("media set changed")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _finish(destination: Path, inventory: bytes, report: Receipt) -> None:
    with _output(destination / "inventory.json") as stream:
        stream.write(inventory)
        _persist(stream)
    _sync(destination / "media")
    _sync(destination)
    marker = destination / ".pending"
    with _output(marker) as stream:
        stream.write(report.model_dump_json().encode())
        _persist(stream)
    # The private, newly created directory has no other writers.
    marker.rename(destination / "report.json")
    _sync(destination)
    _sync(destination.parent)


def _copy(source: Path, raw: bytes, pin: str, destination: Path, previous: Receipt | None) -> dict[str, object]:
    inventory = Inventory.approved(raw, pin)
    before = _snapshot(source, inventory)
    destination = destination.absolute()
    parent = _plain(destination.parent)
    boundary = source.absolute().parent if previous else source.absolute()
    if destination.is_relative_to(boundary) or boundary.is_relative_to(destination):
        raise ValueError("overlapping directories")
    if destination.exists() or destination.is_symlink():
        raise FileExistsError("target already exists")
    if shutil.disk_usage(parent).free < sum(m.size for m in inventory.media) + len(raw) + 65536:
        raise OSError("insufficient space")
    destination.mkdir(mode=0o700)
    media = destination / "media"
    media.mkdir(mode=0o700)
    for item in inventory.media:
        name = item.id + ".img"
        with _output(media / name) as stream:
            _transfer(source / name, item, stream)
            _persist(stream)
    if before != _snapshot(source, inventory):
        raise ValueError("source changed during transfer")
    _check(media, inventory)
    receipt = inventory.receipt(pin, previous.archived_at if previous else _now(), _now() if previous else None)
    _finish(destination, raw, receipt)
    return receipt.model_dump()


def archive(source: Path, inventory: Path, pin: str, destination: Path) -> dict[str, object]:
    return _copy(source, read_small(inventory, 2**20), pin, destination, None)


def _verified(bundle: Path, pin: str) -> tuple[bytes, Receipt]:
    raw = read_small(bundle / "inventory.json", 2**20)
    inventory = Inventory.approved(raw, pin)
    receipt = Receipt.parse(read_small(bundle / "report.json", 4096))
    if receipt != inventory.receipt(pin, receipt.archived_at, receipt.restored_at):
        raise ValueError("receipt does not match inventory")
    _check(bundle / "media", inventory)
    return raw, receipt


def verify(bundle: Path, pin: str) -> dict[str, object]:
    return _verified(bundle, pin)[1].model_dump()


def restore(bundle: Path, pin: str, destination: Path) -> dict[str, object]:
    raw, receipt = _verified(bundle, pin)
    if receipt.restored_at is not None:
        raise ValueError("restore must use the original archive")
    return _copy(bundle / "media", raw, pin, destination, receipt)


def main() -> None:
    parser = argparse.ArgumentParser(description="整集群离线镜像归档、复核及隔离文件还原")
    modes = parser.add_subparsers(dest="mode", required=True)
    for mode in ("archive", "verify", "restore"):
        command = modes.add_parser(mode)
        command.add_argument("source", type=Path)
        command.add_argument("--approved-sha256", required=True)
        if mode == "archive":
            command.add_argument("--inventory", required=True, type=Path)
        if mode != "verify":
            command.add_argument("--destination", required=True, type=Path)
    args = parser.parse_args()
    pin = args.approved_sha256
    try:
        if args.mode == "archive":
            result = archive(args.source, args.inventory, pin, args.destination)
        elif args.mode == "restore":
            result = restore(args.source, pin, args.destination)
        else:
            result = verify(args.source, pin)
        print(Receipt.model_validate(result).model_dump_json())
    except FileExistsError:
        parser.error("目标已存在，请选择新的隔离目录")
    except OSError as exc:
        parser.error(f"介质读写未完成，请核对空间、路径和权限（系统错误 {exc.errno}）")
    except (ValueError, RecursionError, RuntimeError):
        parser.error("未通过清册、文件或回执校验；请核对获批清册与介质完整性")


if __name__ == "__main__":
    main()
