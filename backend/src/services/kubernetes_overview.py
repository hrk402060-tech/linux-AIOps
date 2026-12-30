from datetime import timedelta

from sqlalchemy import and_, func, or_, select, tuple_
from sqlalchemy.orm import Session

from src.models.auth import AuthSession, User
from src.models.kubernetes_cluster import KubernetesCluster, KubernetesClusterCredential
from src.models.kubernetes_collection import KubernetesCollectionRun
from src.models.kubernetes_resource_snapshot import KubernetesResourceSnapshot
from src.services.kubernetes_prometheus import expire_metrics
from src.services.kubernetes_cluster_target_policy import KubernetesTargetPolicy
from src.services.kubernetes_overview_collect import KindResult, RESOURCE_KINDS
from src.services.kubernetes_overview_jobs import current_run, db_now, utc, _requester_valid
from src.services.kubernetes_overview_projection import project_resources, safe_error


def attach_collection_states(
    session: Session, items: list[dict[str, object]], policy: KubernetesTargetPolicy,
) -> None:
    for item in items:
        item.update(collection_state="unobserved", collection_finished_at=None)
    active = {item["id"]: item for item in items if item["lifecycle"] == "active" and item["secret_configured"]}
    if not active or not policy.allowed_networks:
        return
    # Mirror _current_runs' 100-attempt window per cluster, without loading snapshots or secrets.
    run = KubernetesCollectionRun
    scope = [(item["id"], item["revision"], item["credential_revision"]) for item in active.values()]
    ranked = select(
        run.cluster_id, run.source, run.state, run.finished_at, run.requested_by,
        run.requester_revision, run.requester_session_id,
        func.row_number().over(partition_by=run.cluster_id, order_by=(
            run.requested_at.desc(), run.id.desc(),
        )).label("position"),
    ).join(KubernetesClusterCredential, KubernetesClusterCredential.cluster_id == run.cluster_id).where(
        tuple_(run.cluster_id, run.cluster_revision, run.credential_revision).in_(scope),
        run.credential_revision == KubernetesClusterCredential.credential_revision,
        run.policy_digest == policy.digest,
    ).subquery().c
    periodic = and_(
        ranked.source == "periodic", ranked.requested_by.is_(None), ranked.requester_session_id.is_(None),
        ranked.cluster_id.in_([key for key, row in active.items() if row["collection_interval_seconds"] > 0]),
    )
    authorized = select(User.id).join(AuthSession, AuthSession.user_id == User.id).where(
        User.id == ranked.requested_by, User.enabled.is_(True), User.role == "admin",
        User.must_change_password.is_(False), User.access_revision == ranked.requester_revision,
        AuthSession.id == ranked.requester_session_id, AuthSession.revoked_at.is_(None),
        AuthSession.expires_at > db_now(session),
    ).exists()
    valid = select(
        ranked.cluster_id, ranked.state, ranked.finished_at,
        func.row_number().over(partition_by=ranked.cluster_id, order_by=ranked.position).label("position"),
    ).where(ranked.position <= 100, or_(periodic, and_(ranked.source == "manual", authorized))).subquery().c
    for cluster_id, state, finished in session.execute(
        select(valid.cluster_id, valid.state, valid.finished_at).where(valid.position == 1)
    ):
        active[cluster_id].update(collection_state=state, collection_finished_at=utc(finished) if finished else None)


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


def _latest_errors(run: KubernetesCollectionRun | None) -> list[dict[str, str]]:
    if run is None:
        return []
    errors: list[dict[str, str]] = []
    raw = run.projection.get("errors") if isinstance(run.projection, dict) else None
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict) or item.get("resource") not in (*RESOURCE_KINDS, "metrics"):
                continue
            if isinstance(item.get("code"), str):
                errors.append(safe_error(item["resource"], item["code"]))
    if run.error_code or (run.state == "failed" and not errors):
        errors.append(safe_error("collection", run.error_code or "collection_failed"))
    return errors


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
    return {
        **projection, "cluster_id": cluster.id,
        "collection_state": latest.state if latest else "unobserved", "freshness": freshness,
        "collection_finished_at": utc(latest.finished_at) if latest and latest.finished_at else None,
        "run_id": latest.id if latest else None, "snapshot_run_id": snapshot.id if snapshot else None,
        "observed_at": observed_at,
        "last_success_at": success.projection.get("observed_at") if success else None,
        "errors": _latest_errors(latest),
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
