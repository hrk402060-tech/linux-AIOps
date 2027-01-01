"""Cold, offline one-volume transfer in a dedicated Linux mount pod. No cluster API access."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys

from continuity_contract import Object, fields, identifier, load, name, namespace, pattern, require, timestamp
from continuity_volume_media import MAX_BYTES, MAX_ENTRIES, export_file, import_file, inspect_source, regular


def validate(plan: Object) -> None:
    fields(plan, "format batch_id source target inventory approved_at expires_at")
    require(plan["format"] == "offline-files-v1", "invalid media format")
    ids = {identifier(plan["batch_id"])}
    for role in ("source", "target"):
        item = plan[role]
        fields(item, "cluster_uid namespace namespace_uid pvc pvc_uid pv pv_uid volume_id_sha256")
        namespace(item["namespace"])
        name(item["pvc"])
        name(item["pv"])
        pattern(item["volume_id_sha256"], "[a-f0-9]{64}")
        for key in ("cluster_uid", "namespace_uid", "pvc_uid", "pv_uid"):
            require(identifier(item[key]) not in ids, "reused volume identity")
            ids.add(item[key])
    require(plan["source"]["volume_id_sha256"] != plan["target"]["volume_id_sha256"], "shared backing storage")
    stats = plan["inventory"]
    fields(stats, "files directories bytes content_sha256")
    pattern(stats["content_sha256"], "[a-f0-9]{64}")
    require(all(type(stats[key]) is int and stats[key] >= 0 for key in ("files", "directories", "bytes")),
            "invalid inventory counts")
    require(stats["files"] > 0 and stats["files"] + stats["directories"] <= MAX_ENTRIES and stats["bytes"] <= MAX_BYTES,
            "inventory outside limits")
    require(timestamp(plan["approved_at"]) <= datetime.now(timezone.utc) < timestamp(plan["expires_at"]),
            "inactive approval")


def check_observation(plan: Object, facts: Object, role: str, root: Path, read_only: bool) -> None:
    fields(facts, "batch_id identity pod_uid observed_at mount writers read_only")
    require(facts["identity"] == plan[role] and facts["batch_id"] == plan["batch_id"], "target or batch drift")
    require(identifier(facts["pod_uid"]) == os.getenv("POD_UID"), "wrong mount pod")
    require(facts["mount"] == root.as_posix() and facts["read_only"] is read_only, "mount mismatch")
    require(type(facts["writers"]) is int and facts["writers"] == 0, "active writer")
    now = datetime.now(timezone.utc)
    seen = timestamp(facts["observed_at"])
    require(timestamp(plan["approved_at"]) <= seen <= now and now - seen <= timedelta(minutes=10),
            "stale evidence")


def check_mounts(root: str, read_only: bool, text: str) -> None:
    matches = []
    for line in text.splitlines():
        parts = line.split()
        require(len(parts) > 6, "invalid mount info")
        point = parts[4]
        require(not point.startswith(root + "/"), "nested mount")
        if point == root:
            matches.append(parts[5].split(","))
    require(len(matches) == 1 and ("ro" if read_only else "rw") in matches[0], "dedicated mount required")


def check_mount(root: Path, read_only: bool) -> None:
    require(sys.platform == "linux" and root != Path("/") and root.is_dir(), "dedicated Linux mount required")
    regular(root)
    pattern(root.as_posix(), r"/[a-zA-Z0-9./_-]+")
    check_mounts(root.as_posix(), read_only, Path("/proc/self/mountinfo").read_text(encoding="utf8"))
    require(bool(os.statvfs(root).f_flag & os.ST_RDONLY) is read_only, "filesystem mode mismatch")


def run(args: argparse.Namespace) -> Object:
    root = args.root
    read_only = args.action != "import"
    check_mount(root, read_only)
    if args.action == "inspect":
        return {"status": "inspected", "inventory": inspect_source(root)}
    import fcntl

    plan = load(args.manifest, args.manifest_sha256)
    validate(plan)
    facts = load(args.observation, args.observation_sha256)
    check_observation(plan, facts, args.side, root, read_only)
    result = {"manifest_sha256": args.manifest_sha256, "observation_sha256": args.observation_sha256,
              "side": args.side, "inventory": plan["inventory"]}
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.action == "export":
            sha = export_file(root, args.media, args.manifest_sha256, plan["inventory"])
            result.update(status="exported", media_sha256=sha)
        elif args.action == "import":
            import_file(root, args.media, args.media_sha256, args.manifest_sha256, plan["inventory"])
            result.update(status="imported", media_sha256=args.media_sha256)
        else:
            require(inspect_source(root) == plan["inventory"], "unexpected filesystem inventory")
            result.update(status="verified")
    finally:
        os.close(fd)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("inspect", "export", "import", "verify"):
        command = commands.add_parser(action, allow_abbrev=False)
        command.add_argument("--root", type=Path, required=True)
        if action == "inspect":
            continue
        for key in ("manifest", "observation"):
            command.add_argument("--" + key, type=Path, required=True)
            command.add_argument("--" + key + "-sha256", required=True)
        if action == "verify":
            command.add_argument("--side", choices=("source", "target"), required=True)
        else:
            command.set_defaults(side="source" if action == "export" else "target")
            command.add_argument("--media", type=Path, required=True)
        if action == "import":
            command.add_argument("--media-sha256", required=True)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        print(json.dumps(run(args), sort_keys=True))
        return 0
    except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError, RuntimeError) as exc:
        print(f"Volume: {args.action} rejected ({type(exc).__name__})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
