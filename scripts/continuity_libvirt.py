"""Boot approved raw media on a new, isolated libvirt network and verify the restored API."""
from __future__ import annotations

import base64
from collections.abc import Callable
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from uuid import UUID, uuid4
from xml.etree import ElementTree as ET

from continuity_contract import Object, count, fields, identifier, name, namespace, pattern, require, unique
from continuity_volume_media import sync
from src.services import kubernetes_cold_media as cold
from src.services.kubernetes_cold_inventory import Inventory


def virsh(*args: str) -> str:
    result = subprocess.run(
        ["/usr/bin/virsh", "--connect", "qemu:///system", *args],
        check=True, capture_output=True, timeout=45, stdin=subprocess.DEVNULL,
        env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"},
    )
    return result.stdout.decode("utf8").strip()


def prefix(plan: Object) -> str:
    return "dr-" + UUID(plan["batch_id"]).hex


def load_inventory(plan: Object) -> Inventory:
    raw = cold.read_small(Path(plan["archive"]) / "inventory.json", 2**20)
    inv = Inventory.approved(raw, plan["inventory_sha256"])
    require((inv.cluster_id, inv.cluster_revision) == (plan["cluster_id"], plan["cluster_revision"]),
            "wrong cluster or revision")
    require(set(plan["machines"]) == {n.id for n in inv.nodes}, "incomplete machine mapping")
    volumes, macs = [], set()
    for node in inv.nodes:
        vm = plan["machines"][node.id]
        fields(vm, "mac cpus memory_mib extra")
        count(vm["cpus"], 128)
        count(vm["memory_mib"], 1048576)
        pattern(vm["mac"], r"52:54:00(:[0-9a-f]{2}){3}")
        require(vm["mac"] not in macs, "duplicate interface")
        macs.add(vm["mac"])
        require(isinstance(vm["extra"], list) and len(vm["extra"]) + len(node.disks) <= 26, "invalid disk count")
        volumes.extend(vm["extra"])
    require(sorted(volumes) == sorted(inv.volumes), "unmapped volume")
    return inv


def preflight(plan: Object) -> None:
    inv = load_inventory(plan)
    identifier(plan["cluster_uid"])
    require(isinstance(plan["workloads"], dict) and isinstance(plan["claims"], list), "invalid probes")
    require(len(set(plan["claims"])) == len(plan["claims"]), "duplicate claims")
    require(not inv.volumes or bool(plan["claims"]), "PVC checks required")
    for item in [*plan["workloads"], *plan["claims"]]:
        ns, resource = item.split("/")
        namespace(ns)
        name(resource)
    for value in plan["workloads"].values():
        count(value, 10000)
    receipt = cold.verify(Path(plan["archive"]), plan["inventory_sha256"])
    require(receipt["restored_at"] is None, "original archive required")
    require(shutil.disk_usage(Path(plan["output"]).parent).free >= receipt["byte_size"] + 65536, "insufficient space")
    require(prefix(plan) not in virsh("net-list", "--all", "--name").splitlines(), "network exists")
    existing = set(virsh("list", "--all", "--name").splitlines())
    require(not any(prefix(plan) + "-" + node.id in existing for node in inv.nodes), "domain exists")


def domain(plan: Object, node: str, media: Path, disks: list[str]) -> ET.Element:
    vm = plan["machines"][node]
    doc = ET.Element("domain", type="kvm")
    ET.SubElement(doc, "name").text = prefix(plan) + "-" + node
    ET.SubElement(doc, "uuid").text = str(uuid4())
    ET.SubElement(doc, "memory", unit="MiB").text = str(vm["memory_mib"])
    ET.SubElement(doc, "vcpu").text = str(vm["cpus"])
    system = ET.SubElement(doc, "os")
    ET.SubElement(system, "type", arch="x86_64", machine="pc").text = "hvm"
    ET.SubElement(system, "boot", dev="hd")
    features = ET.SubElement(doc, "features")
    for feature in ("acpi", "apic"):
        ET.SubElement(features, feature)
    devices = ET.SubElement(doc, "devices")
    for index, key in enumerate(disks + vm["extra"]):
        disk = ET.SubElement(devices, "disk", type="file", device="disk")
        ET.SubElement(disk, "driver", name="qemu", type="raw")
        ET.SubElement(disk, "source", file=str(media / (key + ".img")))
        ET.SubElement(disk, "target", dev="vd" + chr(97 + index), bus="virtio")
    nic = ET.SubElement(devices, "interface", type="network")
    ET.SubElement(nic, "source", network=prefix(plan))
    ET.SubElement(nic, "mac", address=vm["mac"])
    ET.SubElement(nic, "model", type="virtio")
    channel = ET.SubElement(devices, "channel", type="unix")
    ET.SubElement(channel, "target", type="virtio", name="org.qemu.guest_agent.0")
    return doc


def agent(vm: str, command: str, arguments: Object) -> Object:
    raw = virsh("qemu-agent-command", vm, json.dumps({"execute": command, "arguments": arguments}), "--timeout", "15")
    return json.loads(raw, object_pairs_hook=unique)["return"]


def guest_exec(vm: str, path: str, args: list[str], deadline: float) -> str:
    if time.monotonic() >= deadline:
        raise TimeoutError("probe deadline reached")
    process = agent(vm, "guest-exec", {
        "path": path, "capture-output": True, "arg": args,
    })
    while time.monotonic() < deadline:
        result = agent(vm, "guest-exec-status", {"pid": process["pid"]})
        if result["exited"]:
            if result.get("exitcode") != 0:
                raise ConnectionError("API not yet ready")
            require(not result.get("out-truncated"), "guest result truncated")
            return base64.b64decode(result["out-data"], validate=True).decode("utf8").strip()
        time.sleep(0.25)
    raise TimeoutError("guest read timeout")


def guest_read(vm: str, url: str, deadline: float) -> str:
    args = ["--kubeconfig=/etc/kubernetes/admin.conf", "--request-timeout=10s", "get", "--raw", url]
    return guest_exec(vm, "/usr/bin/kubectl", args, deadline)


def members_ready(plan: Object, inv: Inventory, deadline: float) -> bool:
    members = [node.id for node in inv.nodes if node.etcd]
    directory = "/etc/kubernetes/pki/etcd/"
    args = ["--endpoints=https://127.0.0.1:2379", "--dial-timeout=3s", "--command-timeout=10s",
            "--cacert=" + directory + "ca.crt", "--cert=" + directory + "healthcheck-client.crt",
            "--key=" + directory + "healthcheck-client.key", "--write-out=json", "endpoint", "health", "--cluster"]
    raw = guest_exec(prefix(plan) + "-" + members[0], "/usr/bin/etcdctl", args, deadline)
    endpoints = json.loads(raw, object_pairs_hook=unique)
    return (isinstance(endpoints, list) and len(endpoints) == len(members)
            and len({item["endpoint"] for item in endpoints}) == len(members)
            and all(item["health"] is True for item in endpoints))


def probe(plan: Object, inv: Inventory, deadline: float) -> bool:
    controls = [prefix(plan) + "-" + node.id for node in inv.nodes if node.control_plane]
    if not members_ready(plan, inv, deadline):
        return False
    for machine in controls:
        if guest_read(machine, "/readyz", deadline) != "ok":
            return False

    def get(url: str) -> Object:
        return json.loads(guest_read(controls[0], url, deadline), object_pairs_hook=unique)

    require(get("/api/v1/namespaces/kube-system")["metadata"]["uid"] == plan["cluster_uid"], "cluster UID mismatch")
    nodes = get("/api/v1/nodes")["items"]
    if {row["metadata"]["name"] for row in nodes} != set(plan["machines"]):
        return False
    for node in nodes:
        vm = prefix(plan) + "-" + node["metadata"]["name"]
        boot = guest_exec(vm, "/usr/bin/cat", ["/proc/sys/kernel/random/boot_id"], deadline)
        if node["status"].get("nodeInfo", {}).get("bootID") != identifier(boot):
            return False
        if not any(c["type"] == "Ready" and c["status"] == "True" for c in node["status"]["conditions"]):
            return False
    for claim in plan["claims"]:
        ns, key = claim.split("/")
        pvc = get(f"/api/v1/namespaces/{ns}/persistentvolumeclaims/{key}")
        if pvc["status"].get("phase") != "Bound" or pvc.get("metadata", {}).get("deletionTimestamp"):
            return False
    for workload, replicas in plan["workloads"].items():
        ns, key = workload.split("/")
        deployment = get(f"/apis/apps/v1/namespaces/{ns}/deployments/{key}")
        status = deployment.get("status", {})
        if deployment["spec"]["replicas"] != replicas or deployment["metadata"].get("deletionTimestamp"):
            return False
        if status.get("observedGeneration") != deployment["metadata"]["generation"] or any(
            status.get(k) != replicas for k in ("readyReplicas", "availableReplicas", "updatedReplicas")
        ):
            return False
    return True


def await_cluster(plan: Object, inv: Inventory) -> None:
    deadline = time.monotonic() + plan["timeout_seconds"]
    while time.monotonic() < deadline:
        try:
            if probe(plan, inv, deadline):
                return
        except (subprocess.CalledProcessError, ConnectionError) as exc:
            if time.monotonic() >= deadline:
                raise TimeoutError("guest agent unavailable") from exc
        time.sleep(2)
    raise TimeoutError("cluster not ready")


def launch(output: Path, config: ET.Element, command: str) -> None:
    path = output / (config.findtext("name", "") + ".xml")
    with path.open("xb") as stream:
        ET.ElementTree(config).write(stream, encoding="utf8")
        stream.flush()
        os.fsync(stream.fileno())
    sync(output)
    virsh(command, str(path))


def isolated(network: str) -> None:
    actual = ET.fromstring(virsh("net-dumpxml", network))
    require(actual.findtext("name") == network and actual.find("forward") is None and actual.find("ip") is None,
            "network isolation failed")


def run(plan: Object, output: Path, log: Callable[[str], None]) -> Object:
    inv = load_inventory(plan)
    destination = output / "candidate"
    log("restoring_disks")
    restored = cold.restore(Path(plan["archive"]), plan["inventory_sha256"], destination)
    media = destination / "media"
    # Only the dedicated qemu service group needs traversal and access to the newly restored disks.
    for folder in (output, destination, media):
        folder.chmod(0o710)
    for item in inv.media:
        (media / (item.id + ".img")).chmod(0o660)
    network = prefix(plan)
    net = ET.Element("network")
    ET.SubElement(net, "name").text = network
    ET.SubElement(net, "dns", enable="no")
    log("creating_network")
    launch(output, net, "net-create")
    for node in sorted(inv.nodes, key=lambda row: not row.control_plane):
        isolated(network)
        log("starting_" + node.id)
        launch(output, domain(plan, node.id, media, node.disks), "create")
    log("checking_cluster")
    await_cluster(plan, inv)
    isolated(network)
    for node in inv.nodes:
        require(virsh("domstate", network + "-" + node.id) == "running", "guest stopped")
    return {"status": "isolated_ready", "network": network, "bundle_id": inv.bundle_id,
            "cluster_uid": plan["cluster_uid"], "nodes_ready": len(inv.nodes), "bytes": restored["byte_size"],
            "etcd_healthy": restored["etcd_count"],
            "claims_bound": len(plan["claims"]), "deployments_ready": len(plan["workloads"])}
