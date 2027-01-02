from collections.abc import Iterator
from typing import Any

from sqlalchemy import ColumnElement, Select, String, and_, case, cast, func, literal, or_, select

from src.models.ai_provider import AIProviderAudit
from src.models.alert import Alert, AlertTimeline
from src.models.alert_connector_audit import AlertConnectorAudit
from src.models.alert_notification import AlertNotification, AlertNotificationAudit
from src.models.asset import Asset
from src.models.asset_access import UserAccessAudit
from src.models.auth import LoginAudit
from src.models.cmdb import (
    CmdbApplication, CmdbChangeAudit, CmdbService, CmdbServiceApi, CmdbServiceAsset,
    CmdbServiceDependency, ServiceAssetStatus,
)
from src.models.data_lifecycle import AssetCleanupAudit
from src.models.diagnostic_grant import DiagnosticGrantAudit
from src.models.kubernetes_cluster import KubernetesClusterAudit
from src.models.probes import HttpProbe
from src.models.report import ScanReport
from src.models.scan_task_removal import ScanTaskRemoval
from src.models.security_event import EventDisposition
from src.models.ssh_host_key_audit import SshHostKeyAudit
from src.models.terminal import TerminalCommandAudit, TerminalSession
from src.models.vulnerability import VulnerabilityCase
from src.services.audit_log_history import history_source, scoped_task_ids
from src.services.probe_access import scope_context
from src.services.security_events import disposition_scope


def _entry(
    source: str | ColumnElement[str], prefix: str, key: Any, action: Any, operator: Any,
    detail: Any, target: Any, occurred: Any,
) -> Select[Any]:
    return select(
        (literal(prefix + ":") + cast(key, String())).label("id"),
        literal(source).label("source") if isinstance(source, str) else source.label("source"),
        action.label("action"), operator.label("operator"),
        detail.label("detail"), target.label("target"), occurred.label("occurred_at"),
    )


def _fallback(value: Any, default: Any) -> Any:
    return func.coalesce(func.nullif(value, ""), default)


def _cmdb_scope(allowed: set[str]) -> ColumnElement[bool]:
    c = CmdbChangeAudit
    # Match cmdb_access visibility, including both ends of a service dependency.
    services = select(CmdbServiceAsset.service_id).where(
        CmdbServiceAsset.asset_id.in_(allowed), CmdbServiceAsset.status == ServiceAssetStatus.ACTIVE,
    ).cte("audit_visible_services")
    service_ids = select(services.c.service_id)
    applications = select(CmdbService.application_id).where(CmdbService.id.in_(service_ids))
    ids = {
        "terminal_operation": select(TerminalSession.id).where(TerminalSession.asset_id.in_(allowed)),
        "business": select(CmdbApplication.business_id).where(CmdbApplication.id.in_(applications)),
        "application": applications,
        "service": service_ids,
        "api": select(CmdbServiceApi.id).where(CmdbServiceApi.service_id.in_(service_ids)),
        "service_dependency": select(CmdbServiceDependency.id).where(
            CmdbServiceDependency.source_service_id.in_(service_ids),
            CmdbServiceDependency.target_service_id.in_(service_ids),
        ),
        "http_probe": scope_context(select(HttpProbe), HttpProbe, allowed).with_only_columns(HttpProbe.id),
    }
    public = c.entity_type.not_in([*ids, "service_asset"])
    if not allowed:
        return public
    before = c.before_snapshot["asset_id"].as_string()
    after = c.after_snapshot["asset_id"].as_string()
    return or_(
        public,
        and_(c.entity_type == "service_asset", func.coalesce(before, after).in_(allowed),
             func.coalesce(after, before).in_(allowed)),
        *(and_(c.entity_type == key, c.entity_id.in_(query)) for key, query in ids.items()),
    )


def _mixed_sources(
    source: str | None, dialect: str, allowed: set[str] | None,
) -> Iterator[Select[Any]]:
    if not source or source == "event_disposition":
        e = EventDisposition
        query = _entry("event_disposition", "event", e.id, e.status, e.operator,
                       e.reason, e.event_id, e.created_at)
        if allowed is not None:
            query = query.where(disposition_scope(dialect, allowed))
        yield query
    if not source or source == "alert_notification":
        n = AlertNotificationAudit
        query = _entry("alert_notification", "notification", n.id, n.action, n.operator,
                       n.detail, _fallback(n.notification_id, "smtp-admin"), n.created_at)
        if allowed is not None:
            visible = select(AlertNotification.id).outerjoin(
                Alert, Alert.id == AlertNotification.alert_id,
            ).where(AlertNotification.alert_id.is_(None) | Alert.asset_id.in_(allowed))
            query = query.where(n.notification_id.is_(None) | n.notification_id.in_(visible))
        yield query
    if not source or source in {"platform_setting", "cmdb_change"}:
        c = CmdbChangeAudit
        category = case((c.entity_type == "platform_setting", "platform_setting"), else_="cmdb_change")
        query = _entry(category, "cmdb", c.id, c.action, c.operator_username,
                       c.entity_type + " change; trace_id=" + c.trace_id,
                       c.entity_type + ":" + c.entity_id, c.occurred_at)
        if allowed is not None and source != "platform_setting":
            query = query.where(_cmdb_scope(allowed))
        yield query


def _global_sources(source: str | None, include_kubernetes: bool) -> Iterator[Select[Any]]:
    if not source or source == "ai_provider_config":
        p = AIProviderAudit
        yield _entry("ai_provider_config", "ai-provider", p.id, p.action, p.operator,
                     p.detail, p.provider_name, p.occurred_at)
    if not source or source == "authentication":
        a = LoginAudit
        yield _entry("authentication", "login", a.id,
                     case((a.success, "login_succeeded"), else_="login_failed"),
                     a.username, a.reason, _fallback(a.client_ip, "unknown"), a.occurred_at)
    if not source or source == "alert_connector":
        ac = AlertConnectorAudit
        yield _entry("alert_connector", "alert-connector", ac.id, ac.action, ac.operator,
                     ac.detail, ac.connector_name, ac.occurred_at)
    if not source or source == "user_management":
        u = UserAccessAudit
        yield _entry("user_management", "user-management", u.id, u.action, u.operator_username,
                     u.reason, u.username, u.occurred_at)
    if include_kubernetes and (not source or source == "kubernetes_cluster"):
        k = KubernetesClusterAudit
        yield _entry("kubernetes_cluster", "kubernetes", k.id, k.action, k.actor,
                     k.outcome + "; trace_id=" + func.coalesce(k.trace_id, ""),
                     k.cluster_id, k.created_at)


def _asset_sources(source: str | None, allowed: set[str] | None) -> Iterator[Select[Any]]:
    def scoped(query: Select[Any], key: Any) -> Select[Any]:
        return query if allowed is None else query.where(key.in_(allowed))

    if not source or source == "asset_cleanup":
        a = AssetCleanupAudit
        yield scoped(_entry("asset_cleanup", "cleanup", a.id, literal("physically_deleted"),
                            a.operator, a.reason, a.asset_name, a.deleted_at), a.asset_id)
    if not source or source == "asset_lifecycle":
        query = _entry("asset_lifecycle", "asset", Asset.id, cast(Asset.lifecycle_status, String()),
                       _fallback(Asset.lifecycle_operator, "system"),
                       _fallback(Asset.lifecycle_reason, "资产生命周期状态变更"), Asset.name, Asset.updated_at)
        yield scoped(query.where(Asset.lifecycle_operator.is_not(None)), Asset.id)
    if not source or source == "diagnostic_authorization":
        d = DiagnosticGrantAudit
        yield scoped(_entry("diagnostic_authorization", "diagnostic", d.id, d.action,
                            d.operator, d.reason, d.asset_id, d.created_at), d.asset_id)
    if not source or source == "ssh_host_key":
        s = SshHostKeyAudit
        yield scoped(_entry("ssh_host_key", "ssh-host-key", s.id, s.action, s.operator,
                            s.detail + " · " + s.key_type + " · " + s.fingerprint,
                            s.asset_name, s.occurred_at), s.asset_id)
    if not source or source == "ai_command_approval":
        t = TerminalCommandAudit
        query = _entry("ai_command_approval", "command", t.id, t.status,
                       _fallback(t.reviewed_by, t.requested_by), t.purpose,
                       t.risk_level + " risk command approval", func.coalesce(t.reviewed_at, t.created_at))
        if allowed is not None:
            query = query.join(TerminalSession, t.terminal_session_id == TerminalSession.id)
        yield scoped(query, TerminalSession.asset_id)
    if not source or source == "recovery_verification":
        r = AlertTimeline
        query = _entry("recovery_verification", "recovery", r.id, r.event_type, r.operator,
                       r.note, r.alert_id, r.created_at).where(r.event_type.startswith("recovery_", autoescape=True))
        if allowed is not None:
            query = query.join(Alert, r.alert_id == Alert.id)
        yield scoped(query, Alert.asset_id)


def sources(
    source: str | None, dialect: str, allowed: set[str] | None, include_kubernetes: bool,
) -> Iterator[Select[Any]]:
    yield from _global_sources(source, include_kubernetes)
    yield from _mixed_sources(source, dialect, allowed)
    if allowed == set():
        return
    yield from _asset_sources(source, allowed)
    if not source or source == "vulnerability_disposition":
        query = history_source(dialect, "vulnerability_disposition")
        if allowed is not None:
            query = query.where(VulnerabilityCase.asset_id.in_(allowed))
        yield query
    if not source or source == "report":
        query = history_source(dialect, "report")
        if allowed is not None:
            query = query.where(ScanReport.id.in_(scoped_task_ids(dialect, allowed, reports=True)))
        yield query
    if not source or source == "scan_task_removal":
        r = ScanTaskRemoval
        query = _entry("scan_task_removal", "scan-removal", r.id, literal("removed"),
                       r.operator, r.reason, r.task_id, r.removed_at)
        if allowed is not None:
            query = query.where(r.task_id.in_(scoped_task_ids(dialect, allowed, reports=False)))
        yield query
