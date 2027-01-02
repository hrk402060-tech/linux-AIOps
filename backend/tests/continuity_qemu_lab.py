"""Opt-in offline Linux TCG test with a disposable guest, two ext4 filesystems and a raw disk."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import lzma
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
INIT = """#!/bin/busybox sh
set -eu
/bin/busybox --install -s /bin
mount -t devtmpfs devtmpfs /dev
mount -t proc proc /proc
mount -t sysfs sysfs /sys
for mod in /modules/*.ko; do insmod "$mod"; done
mount /dev/vda /files
mount /dev/vdb /db
if grep -q second_boot /proc/cmdline; then
  n=$(tail -1 /files/orders)
  test "$n" = "$(sqlite3 /db/orders.db 'SELECT COUNT(*) FROM orders;')"
  test "$n" = "$(dd if=/dev/vdc bs=512 count=1 2>/dev/null | tr -d '\\000')"
  test ok = "$(sqlite3 /db/orders.db 'PRAGMA integrity_check;')"
  echo "VERIFIED=$n"
else
  sqlite3 /db/orders.db 'CREATE TABLE orders(seq INTEGER PRIMARY KEY);'
  for i in $(seq 1 2400); do
    echo "$i" >> /files/orders
    sqlite3 /db/orders.db "INSERT INTO orders VALUES ($i);"
    printf '%s\\n' "$i" | dd of=/dev/vdc bs=512 count=1 conv=sync 2>/dev/null
    sync
    echo "COMMIT=$i"
    if read -t 1 request; then
      if [ "$request" = finish ]; then break; fi
    fi
  done
fi
umount /files
umount /db
poweroff -f
"""


def copy_binary(path: str, root: Path) -> None:
    dest = root / path.lstrip("/")
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, dest)


def guest(root: Path) -> Path:
    kernel, = Path("/boot").glob("vmlinuz-*")
    version = kernel.name.removeprefix("vmlinuz-")
    fs = root / "fs"
    for name in ("proc", "sys", "dev", "db", "files", "modules", "bin", "tmp"):
        (fs / name).mkdir(parents=True)
    shutil.copy2("/usr/bin/busybox", fs / "bin/busybox")
    shutil.copy2("/usr/bin/sqlite3", fs / "bin/sqlite3")
    for path in re.findall(r"(/[^\s]+\.so[\d.]*)\s", subprocess.check_output(["ldd", "/usr/bin/sqlite3"], text=True)):
        copy_binary(path, fs)
    modules: list[str] = []
    for name in ("ext4", "virtio_pci", "virtio_blk"):
        lines = subprocess.check_output(["modprobe", "-S", version, "--show-depends", name], text=True)
        for path in re.findall(r"insmod (\S+)", lines):
            if path not in modules:
                modules.append(path)
    for i, path in enumerate(modules):
        data = Path(path).read_bytes()
        (fs / "modules" / f"{i:02}.ko").write_bytes(lzma.decompress(data) if path.endswith(".xz") else data)
    (fs / "init").write_text(INIT)
    (fs / "init").chmod(0o755)
    paths = "\n".join(str(p.relative_to(fs)) for p in fs.rglob("*")) + "\n"
    with (root / "initrd").open("xb") as out:
        subprocess.run(["cpio", "-o", "-H", "newc"], cwd=fs, input=paths.encode(), stdout=out, check=True)
    return kernel


def boot(root: Path, kernel: Path, uid: str, images: dict[str, str], second: bool) -> subprocess.Popen:
    output = root / ("second.log" if second else "first.log")
    args = ["qemu-system-x86_64", "-nodefaults", "-display", "none", "-no-reboot", "-m", "512",
            "-cpu", "max", "-accel", "tcg", "-uuid", uid, "-kernel", str(kernel), "-initrd", str(root / "initrd"),
            "-append", "console=ttyS0 quiet panic=-1" + (" second_boot" if second else ""),
            "-qmp", f"unix:{root}/monitor.sock,server=on,wait=off", "-serial", "stdio"]
    for device, path in images.items():
        args.extend(["-drive", f"file={path},format=raw,if=none,id={device}",
                     "-device", f"virtio-blk-pci,drive={device},id=dev-{device}"])
    with output.open("wb") as stream:
        return subprocess.Popen(args, stdin=subprocess.PIPE, stdout=stream, stderr=subprocess.STDOUT)


def await_commit(proc: subprocess.Popen, root: Path, previous: int) -> int:
    deadline = time.monotonic() + 100
    while time.monotonic() < deadline and proc.poll() is None:
        found = re.findall(rb"COMMIT=(\d+)", (root / "first.log").read_bytes())
        if found and int(found[-1]) > previous:
            return int(found[-1])
        time.sleep(.15)
    raise RuntimeError((root / "first.log").read_text(errors="replace")[-1000:])


def approve(root: Path, proc: subprocess.Popen, vm: str, disks: dict[str, str]) -> dict:
    mapping = root / "boot.json"
    mapping.write_text(json.dumps({"vm_uid": vm, "generation": 1, "state": "ready", "devices": disks}))
    batch = str(uuid4())
    now = datetime.now(timezone.utc)
    rows = []
    for dev, path in disks.items():
        info = Path(path).stat()
        rows.append({"device": dev, "source": path, "target": str(root / ("new-" + dev + ".raw")),
                     "dev": info.st_dev, "ino": info.st_ino, "bytes": info.st_size})
    return {"mode": "mirror", "cluster_id": str(uuid4()), "cluster_revision": 2, "vm_uid": vm,
            "batch_id": batch, "output": str(root / batch), "qmp": str(root / "monitor.sock"), "pid": proc.pid,
            "approved_at": now.isoformat().replace("+00:00", "Z"), "timeout_seconds": 90, "speed_mib": 6,
            "expires_at": (now + timedelta(minutes=4)).isoformat().replace("+00:00", "Z"),
            "mapping": str(mapping), "mapping_sha256": hashlib.sha256(mapping.read_bytes()).hexdigest(),
            "disks": rows}


def migrate(root: Path, proc: subprocess.Popen, plan: dict) -> None:
    cfg = root / "plan.json"
    cfg.write_text(json.dumps(plan))
    args = ["--manifest", str(cfg), "--manifest-sha256", hashlib.sha256(cfg.read_bytes()).hexdigest()]
    cli = [sys.executable, "-B", str(SCRIPTS / "continuity_run.py")]
    subprocess.run([*cli, "check", *args], check=True, timeout=20)
    assert not Path(plan["output"]).exists()
    before = await_commit(proc, root, 0)
    try:
        subprocess.run([*cli, "run", *args, "--confirm", plan["batch_id"]], check=True, timeout=120)
    finally:
        events = Path(plan["output"]) / "events.jsonl"
        if events.exists():
            print("EVENTS", [json.loads(line)["phase"] for line in events.read_text().splitlines()], flush=True)
    during = int(re.findall(rb"COMMIT=(\d+)", (root / "first.log").read_bytes())[-1])
    assert during > before
    after = await_commit(proc, root, during)
    print(f"CONTINUOUS files/sqlite/block before={before} during={during} after={after}", flush=True)
    proc.stdin.write(b"finish\n")
    proc.stdin.flush()
    assert proc.wait(timeout=20) == 0


def destroy(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.kill()
        proc.wait(timeout=10)


def run(root: Path) -> None:
    assert os.listdir("/sys/class/net") == ["lo"]
    kernel = guest(root)
    vm = str(uuid4())
    disks = {}
    for device in ("files", "database", "raw"):
        disk = root / f"src-{device}.raw"
        with disk.open("xb") as handle:
            handle.truncate(32 * 1024**2)
        if device != "raw":
            subprocess.run(["mkfs.ext4", "-q", str(disk)], check=True)
        disks[device] = str(disk)
    proc = boot(root, kernel, vm, disks, False)
    try:
        print("GUEST", await_commit(proc, root, 1), flush=True)
        plan = approve(root, proc, vm, disks)
        migrate(root, proc, plan)
    finally:
        destroy(proc)
    mapping = json.loads((root / "boot.json").read_bytes())
    assert mapping["generation"] == 2 and mapping["state"] == "ready"
    new = {row["device"]: row["target"] for row in plan["disks"]}
    assert new == mapping["devices"]
    proc = boot(root, kernel, vm, new, True)
    try:
        assert proc.wait(timeout=100) == 0
        log = (root / "second.log").read_bytes()
        commits = re.findall(rb"COMMIT=(\d+)", (root / "first.log").read_bytes())
        assert re.findall(rb"VERIFIED=(\d+)", log) == [commits[-1]], log[-600:]
        print("REBOOT_OK", int(commits[-1]), "ext4+sqlite-integrity+raw")
    finally:
        destroy(proc)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        run(Path(folder))
