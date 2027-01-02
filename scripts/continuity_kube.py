"""Read live Kubernetes identities and conditionally change a single approved Deployment."""
from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import ssl
import stat
import time
from urllib.parse import urlsplit

from continuity_contract import Object, digest, encode, fields, identifier, name, namespace, pattern, require, unique
from continuity_volume_media import regular


def validate_side(side: Object, seen: set[str]) -> None:
    fields(side, "server ca ca_sha256 token_file cluster_uid namespace namespace_uid deployment deployment_uid "
                 "template_sha256 volumes")
    pattern(side["server"], r"https://[a-zA-Z0-9.-]+:[1-9][0-9]{0,4}")
    require(bool(urlsplit(side["server"]).port), "explicit server port required")
    for key in ("ca", "token_file"):
        require(Path(side[key]).is_absolute(), "absolute credential path required")
    for key in ("ca_sha256", "template_sha256"):
        pattern(side[key], "[a-f0-9]{64}")
    namespace(side["namespace"])
    name(side["deployment"])
    for key in ("cluster_uid", "namespace_uid", "deployment_uid"):
        require(identifier(side[key]) not in seen, "duplicate identity")
        seen.add(side[key])
    volumes = side["volumes"]
    require(isinstance(volumes, list) and 2 <= len(volumes) <= 16, "expected two to sixteen volumes")
    for vol in volumes:
        fields(vol, "pvc pv pvc_uid pv_uid mount mount_sha256 volume_id_sha256")
        name(vol["pvc"])
        name(vol["pv"])
        for key in ("pvc_uid", "pv_uid"):
            identifier(vol[key])
        for key in ("mount_sha256", "volume_id_sha256"):
            pattern(vol[key], "[a-f0-9]{64}")
        for key in ("pvc_uid", "pv_uid", "volume_id_sha256", "mount_sha256"):
            require(vol[key] not in seen, "shared storage or identity")
            seen.add(vol[key])
    for key in ("pvc", "pv"):
        require(len({v[key] for v in volumes}) == len(volumes), "duplicate volume")


def read_credential(path: Path, private: bool) -> bytes:
    regular(path)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= 65536,
                "invalid credential file")
        require(not private or not info.st_mode & 0o077 and info.st_uid == os.geteuid(), "private token required")
        return stream.read(65536)


def request(side: Object, url: str, body: list[Object] | None = None) -> Object:
    server = urlsplit(side["server"])
    ca = read_credential(Path(side["ca"]), False)
    require(digest(ca) == side["ca_sha256"], "certificate pin mismatch")
    context = ssl.create_default_context(cadata=ca.decode("ascii"))
    token = read_credential(Path(side["token_file"]), True).decode("ascii").strip()
    pattern(token, r"[A-Za-z0-9._~+/=-]{1,16384}")
    connection = http.client.HTTPSConnection(server.hostname, server.port, timeout=15, context=context)
    headers = {"Authorization": "Bearer " + token, "Accept": "application/json"}
    try:
        if body is None:
            connection.request("GET", url, headers=headers)
        else:
            headers["Content-Type"] = "application/json-patch+json"
            connection.request("PATCH", url, body=encode(body), headers=headers)
        response = connection.getresponse()
        require(response.status == 200, "API request refused")
        raw = response.read(8 * 1024**2 + 1)
    except http.client.HTTPException as exc:
        raise OSError("Kubernetes API failed") from exc
    finally:
        connection.close()
    require(len(raw) <= 8 * 1024**2, "oversized API result")
    result = json.loads(raw, object_pairs_hook=unique)
    require(isinstance(result, dict) and not result.get("metadata", {}).get("continue"), "incomplete API result")
    return result


def check_uid(obj: Object, expected: str) -> None:
    meta = obj["metadata"]
    require(meta["uid"] == expected and not meta.get("deletionTimestamp"), "identity changed")


def check_volume(side: Object, vol: Object) -> None:
    ns = side["namespace"]
    pvc = request(side, f"/api/v1/namespaces/{ns}/persistentvolumeclaims/{vol['pvc']}")
    pv = request(side, f"/api/v1/persistentvolumes/{vol['pv']}")
    check_uid(pvc, vol["pvc_uid"])
    check_uid(pv, vol["pv_uid"])
    require(all(item["status"]["phase"] == "Bound" and item["spec"]["volumeMode"] == "Filesystem"
                for item in (pvc, pv)), "bound filesystems required")
    ref = pv["spec"]["claimRef"]
    require(pvc["spec"]["volumeName"] == vol["pv"] and "ReadWriteMany" in pvc["spec"]["accessModes"]
            and (ref["namespace"], ref["name"], ref["uid"]) == (ns, vol["pvc"], vol["pvc_uid"]),
            "volume binding mismatch")
    csi = pv["spec"]["csi"]
    require(digest((csi["driver"] + "\n" + csi["volumeHandle"]).encode()) == vol["volume_id_sha256"],
            "backing volume changed")


def claims(spec: Object) -> set[str]:
    return {v["persistentVolumeClaim"]["claimName"] for v in spec.get("volumes", []) if "persistentVolumeClaim" in v}


def controller(obj: Object, kind: str) -> Object:
    owner, = [r for r in obj["metadata"]["ownerReferences"] if r.get("controller") is True]
    require(owner["kind"] == kind, "unapproved controller")
    name(owner["name"])
    return owner


def pods_ready(side: Object, wanted: set[str], replicas: int) -> bool:
    ns = side["namespace"]
    pods = request(side, f"/api/v1/namespaces/{ns}/pods")["items"]
    mounted = [p for p in pods if wanted.intersection(claims(p["spec"]))]
    if not replicas:
        return not mounted
    if len(mounted) != 1:
        return False
    pod = mounted[0]
    ref = controller(pod, "ReplicaSet")
    rs = request(side, f"/apis/apps/v1/namespaces/{ns}/replicasets/{ref['name']}")
    check_uid(rs, ref["uid"])
    parent = controller(rs, "Deployment")
    require((parent["uid"], parent["name"]) == (side["deployment_uid"], side["deployment"]),
            "unexpected volume consumer")
    return (not pod["metadata"].get("deletionTimestamp") and claims(pod["spec"]) == wanted
            and pod["status"].get("phase") == "Running"
            and any(c["type"] == "Ready" and c["status"] == "True" for c in pod["status"].get("conditions", [])))


def deployment_path(side: Object) -> str:
    return f"/apis/apps/v1/namespaces/{side['namespace']}/deployments/{side['deployment']}"


def inspect(side: Object, replicas: int) -> Object | None:
    ns = side["namespace"]
    check_uid(request(side, "/api/v1/namespaces/kube-system"), side["cluster_uid"])
    check_uid(request(side, f"/api/v1/namespaces/{ns}"), side["namespace_uid"])
    for volume in side["volumes"]:
        check_volume(side, volume)
    autoscalers = request(side, f"/apis/autoscaling/v2/namespaces/{ns}/horizontalpodautoscalers")
    for hpa in autoscalers["items"]:
        ref = hpa["spec"]["scaleTargetRef"]
        require((ref["kind"], ref["name"]) != ("Deployment", side["deployment"]), "autoscaling active")
    deployment = request(side, deployment_path(side))
    check_uid(deployment, side["deployment_uid"])
    spec = deployment["spec"]
    template = spec["template"]
    wanted = {v["pvc"] for v in side["volumes"]}
    require(digest(encode(template)) == side["template_sha256"] and claims(template["spec"]) == wanted,
            "workload template drift")
    mounted = {item["name"] for c in template["spec"]["containers"] for item in c.get("volumeMounts", [])
               if not item.get("readOnly") and not item.get("subPath") and not item.get("subPathExpr")}
    pvc_volumes = [v for v in template["spec"]["volumes"] if "persistentVolumeClaim" in v]
    require(len(pvc_volumes) == len(wanted) and all(v["name"] in mounted and not v["persistentVolumeClaim"].get(
        "readOnly") for v in pvc_volumes), "whole writable claims required")
    require(not spec.get("paused") and spec["replicas"] == replicas, "unexpected replica count")
    state, meta = deployment.get("status", {}), deployment["metadata"]
    counts = ("readyReplicas", "availableReplicas", "updatedReplicas", "replicas")
    if state.get("observedGeneration") != meta["generation"] or any(state.get(key, 0) != replicas for key in counts):
        return None
    return meta if pods_ready(side, wanted, replicas) else None


def observed(side: Object, replicas: int, timeout: int = 0) -> Object:
    deadline = time.monotonic() + timeout
    while True:
        meta = inspect(side, replicas)
        if meta:
            return meta
        if time.monotonic() >= deadline:
            raise ValueError("writer state unconfirmed")
        time.sleep(1)


def scale(side: Object, meta: Object, replicas: int) -> None:
    body = [
        {"op": "test", "path": "/metadata/uid", "value": side["deployment_uid"]},
        {"op": "test", "path": "/metadata/resourceVersion", "value": meta["resourceVersion"]},
        {"op": "test", "path": "/spec/replicas", "value": 1 - replicas},
        {"op": "replace", "path": "/spec/replicas", "value": replicas},
    ]
    # A timeout is an unknown write result. Do not replay the patch or switch the other end back.
    updated = request(side, deployment_path(side), body)
    check_uid(updated, side["deployment_uid"])
    require(updated["spec"]["replicas"] == replicas, "scale unconfirmed")
