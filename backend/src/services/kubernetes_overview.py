from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.models.kubernetes_cluster import KubernetesCluster
from src.models.kubernetes_collection import KubernetesCollectionRun
from src.models.kubernetes_resource_snapshot import KubernetesResourceSnapshot
from src.services.kubernetes_prometheus import expire_metrics
from src.services.kubernetes_cluster_target_policy import KubernetesTargetPolicy
from src.services.kubernetes_overview_collect import KindResult, RESOURCE_KINDS
from src.services.kubernetes_overview_jobs import current_run, db_now, utc, _requester_valid
from src.services.kubernetes_overview_projection import project_resources, safe_error


def _current_runs(
    session: Session, cluster: KubernetesCluster, policy: KubernetesTargetPolicy,
    snapshot_run_id: str | None = None,
) -> list[KubernetesCollectionRun]:
    statement = select(KubernetesCollectionRun).where(
        KubernetesCollectionRun.cluster_id == cluster.id,
        KubernetesCollectionRun.cluster_revision == cluster.revision,
        KubernetesCollectionRun.credential_revision == cluster.credential_revision,
        KubernetesCollectionRun.policy_digest == policy.digest,
    )
    if snapshot_run_id is not None:
        statement = statement.where(KubernetesCollectionRun.id == snapshot_run_id)
    rows = session.scalars(statement.order_by(
        KubernetesCollectionRun.requested_at.desc(), KubernetesCollectionRun.id.desc(),
    ).limit(100))
    now = db_now(session)
    return [run for run in rows if current_run(session, cluster, run, policy)
            and _requester_valid(session, run, now)]


def _has_snapshot(run: KubernetesCollectionRun) -> bool:
    return run.state in {"complete", "partial"} and bool(run.projection)


def find_snapshot(
    session: Session, cluster: KubernetesCluster, policy: KubernetesTargetPolicy,
    snapshot_run_id: str | None,
) -> KubernetesCollectionRun | None:
    return next((run for run in _current_runs(session, cluster, policy, snapshot_run_id)
                 if _has_snapshot(run)), None)


def snapshot_metadata(run: KubernetesCollectionRun | None) -> dict[str, object]:
    projection = run.projection or {} if run else {}
    return {
        "run_id": run.id if run else None,
        "state": run.state if run else "unobserved",
        "observed_at": projection.get("observed_at"),
    }


def _resource_matches(item: dict[str, object], search: str | None, status: str | None) -> bool:
    if search and search.casefold() not in " ".join(
        str(item.get(key) or "") for key in ("name", "namespace", "uid", "node_name")
    ).casefold():
        return False
    if not status:
        return True
    values = {
        str(item.get(key)).casefold()
        for key in ("phase", "reason", "service_type", "ready", "kubelet_version")
        if item.get(key) is not None
    }
    if item.get("ready") is True:
        values.add("ready")
    if item.get("ready") is False:
        values.add("notready")
    return status.casefold() in values


def _resource_coverage(
    run: KubernetesCollectionRun | None, kind: str, stored_count: int,
) -> tuple[str, int | None, bool]:
    projection = run.projection or {} if run else {}
    resources = projection.get("resources", {})
    summary = resources.get(kind) if isinstance(resources, dict) else None
    if not isinstance(summary, dict) or summary.get("state") not in ("complete", "partial", "failed"):
        return "unobserved", None, False
    state = str(summary["state"])
    total = summary.get("total")
    if state != "complete" or type(total) is not int or total < 0:
        return state, None, False
    return state, total, total == stored_count


def resource_page(
    session: Session, cluster_id: str, run: KubernetesCollectionRun | None, kind: str,
    namespace: str | None, search: str | None, status: str | None, offset: int, limit: int,
) -> dict[str, object]:
    rows: list[KubernetesResourceSnapshot] = []
    if run is not None:
        rows = list(session.scalars(select(KubernetesResourceSnapshot).where(
            KubernetesResourceSnapshot.cluster_id == cluster_id,
            KubernetesResourceSnapshot.run_id == run.id,
            KubernetesResourceSnapshot.kind == kind,
        ).order_by(
            KubernetesResourceSnapshot.namespace, KubernetesResourceSnapshot.name, KubernetesResourceSnapshot.uid,
        ).limit(2000)))
    items = [
        dict(row.projection) for row in rows
        if (namespace is None or row.namespace == namespace) and _resource_matches(row.projection, search, status)
    ]
    resource_state, resource_total, complete = _resource_coverage(run, kind, len(rows))
    return {
        "cluster_id": cluster_id, "kind": kind, **snapshot_metadata(run),
        "resource_state": resource_state, "resource_total": resource_total, "browse_complete": complete,
        "partial": run is not None and not complete, "total": len(items) if complete else None,
        "available_count": len(items), "items": items[offset:offset + limit],
    }


def overview(session: Session, cluster: KubernetesCluster, policy: KubernetesTargetPolicy) -> dict[str, object]:
    empty = project_resources({kind: KindResult("unobserved", [], None) for kind in RESOURCE_KINDS})
    rows = _current_runs(session, cluster, policy)
    latest = rows[0] if rows else None
    snapshot = next((run for run in rows if _has_snapshot(run)), None)
    success = next((run for run in rows if run.state == "complete" and _has_snapshot(run)), None)
    projection = {**empty, **snapshot.projection} if snapshot else empty
    observed_at = projection.get("observed_at")
    now = db_now(session)
    freshness = "unobserved" if latest is None else "unavailable"
    if snapshot and snapshot.finished_at:
        age = now - utc(snapshot.finished_at)
        threshold = timedelta(seconds=max(180, cluster.collection_interval_seconds * 3))
        freshness = "fresh" if age <= threshold and latest.state not in {"failed", "cancelled"} else "stale"
    if cluster.lifecycle != "active":
        freshness = "unavailable"
    projection["metrics"] = expire_metrics(projection["metrics"], now, cluster.collection_interval_seconds, freshness)
    errors = list(projection.get("errors", []))
    if latest and latest.error_code:
        errors.append(safe_error("collection", latest.error_code))
    return {
        **projection, "cluster_id": cluster.id,
        "collection_state": latest.state if latest else "unobserved", "freshness": freshness,
        "run_id": latest.id if latest else None, "snapshot_run_id": snapshot.id if snapshot else None,
        "observed_at": observed_at,
        "last_success_at": success.projection.get("observed_at") if success else None, "errors": errors,
    }


def serialize_run(
    run: KubernetesCollectionRun, state: str | None = None, error_code: str | None = None,
) -> dict[str, object]:
    return {
        "cluster_id": run.cluster_id, "run_id": run.id, "state": state or run.state,
        "trace_id": run.trace_id,
        "requested_at": run.requested_at, "started_at": run.started_at,
        "finished_at": run.finished_at,
        "error_code": error_code if error_code is not None else run.error_code,
    }
