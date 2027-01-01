"""Validate only projected objects and independently measured volume fingerprints."""
from continuity import match
from continuity_contract import Object, count, fields, identifier, name, pattern, require, timestamp

WORKLOADS = {"Deployment", "StatefulSet"}
Key = tuple[str, str, str]
Inventory = dict[Key, Object]


def expected_scope(plan: Object, before: Object) -> tuple[set[Key], set[str]]:
    expected: set[Key] = set()
    source_ids: set[str] = set()
    namespaces = " ".join(row["source"] for row in plan["namespaces"])
    fields(before["extras"], namespaces)
    fields(before["source_volume_ids"], namespaces)
    for row in plan["namespaces"]:
        source, target = row["source"], row["target"]
        additional = before["extras"][source]
        require(isinstance(additional, list) and len(additional) == len(set(additional)), "invalid extra inventory")
        for item in additional:
            pattern(item, r"(service|configmap)/[a-z0-9-]+")
            kind, label = item.split("/")
            name(label)
            expected.add((target, kind, label))
        for item in row["workloads"]:
            kind, label = item.split("/")
            expected.add((target, kind, label))
        media = before["source_volume_ids"][source]
        fields(media, " ".join(row["volumes"]))
        for label, sha in media.items():
            pattern(sha, "[a-f0-9]{64}")
            require(sha not in source_ids, "reused source volume")
            source_ids.add(sha)
            expected.add((target, "persistentvolumeclaim", label))
    require(len(expected) + len(source_ids) == plan["backup"]["restore_items"], "approved scope count mismatch")
    return expected, source_ids


def check_controller(item: Object, replicas: int, ready: bool) -> None:
    generation = item["metadata"]["generation"]
    count(generation, 2**63 - 1)
    match(item["spec"], {"replicas": replicas}, "workload replicas")
    if not ready:
        return
    status = item["status"]
    expected = {"observedGeneration": generation, "replicas": replicas, "readyReplicas": replicas,
                "updatedReplicas": replicas, "availableReplicas": replicas}
    if item["kind"] == "StatefulSet":
        revision = status["currentRevision"]
        pattern(revision, r"[a-z0-9][a-z0-9.-]{0,251}[a-z0-9]")
        expected.update(currentRevision=revision, updateRevision=revision, currentReplicas=replicas)
    else:
        expected.update(unavailableReplicas=0)
    match(status, expected, "workload convergence")


def check_object(item: Object, labels: Object, ids: set[str], ready: bool) -> Key:
    kind = item["kind"]
    require(kind in WORKLOADS | {"Service", "ConfigMap", "PersistentVolume", "PersistentVolumeClaim"},
            "unapproved inventory kind")
    require(item["apiVersion"] == ("apps/v1" if kind in WORKLOADS else "v1"), "invalid API version")
    meta = item["metadata"]
    common = "name uid deletionTimestamp labels"
    if kind != "PersistentVolume":
        common += " namespace"
    fields(meta, common + (" generation" if kind in WORKLOADS else ""))
    require(meta["deletionTimestamp"] is None and identifier(meta["uid"]) not in ids, "object deleted or UID reused")
    ids.add(meta["uid"])
    name(meta["name"])
    match(meta["labels"], labels, "Velero lineage")
    shape = "apiVersion kind metadata"
    if kind != "ConfigMap":
        shape += " spec"
    if kind in {"PersistentVolume", "PersistentVolumeClaim"} or (kind in WORKLOADS and ready):
        shape += " status"
    fields(item, shape)
    if kind == "Service":
        match(item["spec"], {"type": "ClusterIP"}, "internal service")
    if kind in {"PersistentVolume", "PersistentVolumeClaim"}:
        match(item["status"], {"phase": "Bound"}, "volume phase")
    if kind == "PersistentVolumeClaim":
        fields(item["spec"], "volumeName")
        name(item["spec"]["volumeName"])
    return meta.get("namespace", ""), kind.lower(), meta["name"]


def inventory(plan: Object, snapshot: Object, ids: set[str], expected: set[Key], ready: bool) -> Inventory:
    restored = snapshot["restore"]
    labels = {"velero.io/backup-name": restored["spec"]["backupName"],
              "velero.io/restore-name": restored["metadata"]["name"]}
    items = snapshot["items"]
    require(isinstance(items, list) and len(items) == plan["backup"]["restore_items"], "restored item count")
    found: Inventory = {}
    for item in items:
        key = check_object(item, labels, ids, ready)
        require(key not in found, "duplicate inventory object")
        found[key] = item
    require({key for key in found if key[1] != "persistentvolume"} == expected, "object inventory drift")
    for row in plan["namespaces"]:
        for resource, replicas in row["workloads"].items():
            kind, label = resource.split("/")
            check_controller(found[row["target"], kind, label], replicas, ready)
    return found


def check_bindings(plan: Object, rows: list[Object], found: Inventory, source_ids: set[str]) -> list[Object]:
    used = set(source_ids)
    readings = []
    for row in plan["namespaces"]:
        namespace = row["target"]
        for label, content in row["volumes"].items():
            pvc = found[namespace, "persistentvolumeclaim", label]
            pv = found["", "persistentvolume", pvc["spec"]["volumeName"]]
            fields(pv["spec"], "claimRef volume_id_sha256")
            match(pv["spec"]["claimRef"], {"namespace": namespace, "name": label,
                                         "uid": pvc["metadata"]["uid"]}, "PVC owner")
            handle = pv["spec"]["volume_id_sha256"]
            pattern(handle, "[a-f0-9]{64}")
            require(handle not in used, "reused volume handle")
            used.add(handle)
            readings.append({"namespace": namespace, "namespace_uid": rows[0]["facts"]["target_namespaces"][namespace],
                             "pvc": label, "pvc_uid": pvc["metadata"]["uid"], "pv_uid": pv["metadata"]["uid"],
                             "volume_id_sha256": handle, "content_sha256": content})
    return readings


def check_media(media: Object, pin: str, rows: list[Object], expected: list[Object]) -> None:
    fields(media, "manifest_sha256 source_uid target_uid restore_uid checked_at items")
    require(timestamp(rows[2]["checked_at"]) <= timestamp(media["checked_at"]) <= timestamp(rows[3]["checked_at"]),
            "out-of-order measurement")
    require(media["manifest_sha256"] == pin and media["source_uid"] == rows[0]["source_uid"]
            and media["target_uid"] == rows[0]["target_uid"] and media["restore_uid"] == rows[2]["facts"]["restore_uid"],
            "measurement identity mismatch")
    require(isinstance(media["items"], list), "invalid measurements")
    match(sorted(media["items"], key=lambda item: item["pvc_uid"]),
          sorted(expected, key=lambda item: item["pvc_uid"]), "independent measurements")


def compare_ready(restored: Inventory, ready: Inventory) -> None:
    require(ready.keys() == restored.keys(), "inventory changed")
    for key, current in ready.items():
        baseline = dict(current)
        if current["kind"] in WORKLOADS:
            baseline.pop("status")
        match(baseline, restored[key], "replacement or spec drift")
