"""Approved Linux recovery and migration jobs. Check never changes an environment."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
from xml.etree.ElementTree import ParseError

from continuity_contract import Object, count, digest, encode, fields, identifier, load, require, timestamp
from continuity_volume_media import publish, regular, sync
import continuity_live
import continuity_atomic
import continuity_mirror

COMMON = "batch_id cluster_id cluster_revision approved_at expires_at output timeout_seconds mode "
ERRORS = (OSError, ValueError, TypeError, KeyError, RuntimeError, IndexError, AttributeError,
          OverflowError, subprocess.SubprocessError, ParseError, ImportError)
MESSAGES = {
    "approval not active": "审批尚未生效或已过期",
    "batch confirmation required": "请核对批次确认编号",
    "operation does not match": "所选操作与清册模式不符",
    "file size or independent digest mismatch": "请核对清册大小和独立摘要",
    "fresh batch directory required": "批次输出路径无效或已存在",
    "private job parent required": "输出父目录须禁止组或其他用户写入",
    "mount identity drift": "实际挂载与批准身份不一致",
    "writer state unconfirmed": "无法核实业务写入状态",
    "API request refused": "集群接口拒绝请求",
    "workload template drift": "工作负载模板或使用的卷已变化",
    "writable empty target required": "目标卷必须可写且为空",
    "empty source or insufficient capacity": "源卷没有常规文件或目标空间不足",
    "domain exists": "目标虚机已存在",
    "network exists": "目标网络已存在",
    "network isolation failed": "网络隔离检查未通过",
    "cluster UID mismatch": "隔离集群身份不符",
}


def diagnostic(exc: BaseException) -> str:
    if type(exc) is ValueError:
        return MESSAGES.get(str(exc), "校验未通过")
    return type(exc).__name__


def active(plan: Object) -> None:
    require(timestamp(plan["approved_at"]) <= datetime.now(timezone.utc) < timestamp(plan["expires_at"]),
            "approval not active")


def validate(plan: Object) -> Path:
    require(sys.platform == "linux", "Linux required")
    modes = {"cluster": "archive inventory_sha256 cluster_uid machines workloads claims", "volumes": "source target",
             "mirror": "vm_uid qmp pid mapping mapping_sha256 speed_mib disks",
             "atomic": "catalog group_id generation source target",
             "takeover": "recovery recovery_sha256 receipt_sha256 source_id target_id gateway generation "
                         "checkpoint failures interval_seconds marker_sha256"}
    modes["cycle"] = modes["takeover"] + " stream returns"
    require(plan["mode"] in modes, "unknown mode")
    extra = modes[plan["mode"]]
    fields(plan, COMMON + extra)
    require(identifier(plan["batch_id"]) != identifier(plan["cluster_id"]), "batch identity reused")
    count(plan["cluster_revision"], 2**31 - 1)
    count(plan["timeout_seconds"], 3600)
    active(plan)
    output = Path(plan["output"])
    regular(output.parent)
    require(output.name == plan["batch_id"] and not os.path.lexists(output), "fresh batch directory required")
    require(not output.parent.stat().st_mode & 0o022, "private job parent required")
    if plan["mode"] == "mirror":
        continuity_mirror.validate(plan)
    elif plan["mode"] == "atomic":
        continuity_atomic.validate(plan, output)
    elif plan["mode"] == "volumes":
        continuity_live.validate(plan, output)
    elif plan["mode"] == "cluster":
        archive = Path(plan["archive"])
        regular(archive)
        require(not output.is_relative_to(archive), "archive and output overlap")
    else:
        import continuity_gate
        root = Path(plan["gateway"])
        continuity_gate.private(root)
        require(not output.is_relative_to(root), "output inside gateway")
    return output


def execute(plan: Object, pin: str, output: Path, check: bool) -> Object:
    common = {key: plan[key] for key in ("mode", "batch_id", "cluster_id", "cluster_revision")}
    common["manifest_sha256"] = pin
    if plan["mode"] in ("cluster", "takeover", "cycle"):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
        try:
            if plan["mode"] == "cluster":
                import continuity_libvirt as runner
            elif plan["mode"] == "cycle":
                import continuity_cycle as runner
            else:
                import continuity_takeover as runner
        finally:
            del sys.path[0]
    elif plan["mode"] == "mirror":
        runner = continuity_mirror
    elif plan["mode"] == "atomic":
        runner = continuity_atomic
    else:
        runner = continuity_live
    if check:
        runner.preflight(plan)
        return {**common, "status": "checked"}
    output.mkdir(mode=0o700)
    sync(output.parent)
    with (output / "events.jsonl").open("x", encoding="utf8") as events:
        sync(output)

        def log(phase: str, error: str = "") -> None:
            event = {**common, "phase": phase, "time": datetime.now(timezone.utc).isoformat(), "error": error}
            events.write(json.dumps(event) + "\n")
            events.flush()
            os.fsync(events.fileno())
            if not error:
                active(plan)

        try:
            log("preflight")
            runner.preflight(plan)
            result = {**common, **runner.run(plan, output, log)}
            log("verified")
            data = encode(result)
            with (output / ".pending").open("xb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            publish(output / ".pending", output / "result.json")
        except (*ERRORS, KeyboardInterrupt) as exc:
            log("failed", diagnostic(exc))
            raise
        return {**result, "result_sha256": digest(data)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("action", choices=("check", "run"))
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--expect-mode", choices=("cluster", "volumes", "atomic", "takeover", "cycle", "mirror"))
    parser.add_argument("--confirm")
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        plan = load(args.manifest, args.manifest_sha256)
        require(not args.expect_mode or plan["mode"] == args.expect_mode, "operation does not match")
        output = validate(plan)
        check = args.action == "check"
        require(args.confirm == (None if check else plan["batch_id"]), "batch confirmation required")
        print(json.dumps(execute(plan, args.manifest_sha256, output, check), sort_keys=True))
        return 0
    except ERRORS as exc:
        # Never serialize arbitrary provider diagnostics, paths, tokens or Kubernetes objects.
        print(f"Continuity {args.action} 执行失败：{diagnostic(exc)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
