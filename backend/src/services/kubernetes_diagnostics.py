import ipaddress
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from cryptography.exceptions import InvalidTag
from sqlalchemy.orm import Session

from src.models.asset import Asset
from src.models.diagnostic_grant import DiagnosticGrant
from src.services import alert_diagnostics, diagnostic_grants, kubernetes_grants
from src.services.crypto import CredentialCryptoError, CredentialVault
from src.services.kubernetes_projection import project_list
from src.services.kubernetes_transport import (
    FAILURE_CODES, KubernetesTransport, KubernetesTransportError, NAMESPACE, TOTAL_SECONDS, endpoint_target,
)

POLICY_VERSION = 'readonly-kubernetes-2026.11.30'
MAX_EVIDENCE_CHARS = 12000
MAX_ITEMS = 150
MAX_PAGES = 3
METADATA_RESERVE = 3072
ACTIONS = {'kubernetes.pods': ('pods',), 'kubernetes.events': ('events',),
           'kubernetes.workloads': ('deployments', 'statefulsets', 'daemonsets')}


@dataclass
class _ScopeEvidence:
    namespace: str
    rows: list[dict[str, object]] = field(default_factory=list)
    omitted: dict[str, int] = field(default_factory=dict)

    def encode(self) -> str:
        payload = {'namespace': self.namespace, 'items': self.rows}
        if self.omitted:
            payload['omitted'] = self.omitted
        return json.dumps(payload, ensure_ascii=True, separators=(',', ':'))


@dataclass
class _Observation:
    revision: int
    evidence: dict[str, str] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)
    items_read: int = 0
    item_quota: int = MAX_ITEMS
    evidence_quota: int = MAX_EVIDENCE_CHARS - METADATA_RESERVE

    def metadata(self) -> dict[str, str]:
        return {'collection_mode': 'restricted_read_only_kubernetes', 'read_only': 'true',
                'remediation': 'disabled', 'grant_revision': str(self.revision),
                'policy_version': POLICY_VERSION,
                'action_errors': json.dumps(self.errors, ensure_ascii=True, separators=(',', ':'))}

    def combined(self) -> dict[str, str]:
        return {**self.metadata(), **self.evidence}

    def store(self, key: str, scope: _ScopeEvidence) -> None:
        encoded = scope.encode()
        other = sum(len(value) for name, value in self.evidence.items() if name != key)
        # Reserve space for every scoped action's fixed error code and mandatory metadata.
        if (len(encoded) > self.evidence_quota
            or len(encoded) + other > MAX_EVIDENCE_CHARS - METADATA_RESERVE):
            raise KubernetesTransportError('evidence_limit')
        self.evidence[key] = encoded


def _scope(asset: Asset, grant: DiagnosticGrant) -> tuple[list[str], list[str], str]:
    config = grant.kubernetes_config
    if grant.kind != 'kubernetes' or not isinstance(config, dict):
        raise KubernetesTransportError('invalid_configuration')
    actions, namespaces, endpoint = grant.action_ids, config.get('namespaces'), config.get('endpoint')
    if (not isinstance(actions, list) or not 1 <= len(actions) <= 3
        or any(not isinstance(action, str) or action not in ACTIONS for action in actions)
        or len(set(actions)) != len(actions) or not isinstance(namespaces, list)
        or not 1 <= len(namespaces) <= 3
        or any(not isinstance(name, str) or not NAMESPACE.fullmatch(name) for name in namespaces)
        or len(set(namespaces)) != len(namespaces) or not isinstance(endpoint, str)):
        raise KubernetesTransportError('invalid_configuration')
    host, _ = endpoint_target(endpoint)
    try:
        if ipaddress.ip_address(host) != ipaddress.ip_address(asset.host):
            raise ValueError('invalid')
    except ValueError:
        raise KubernetesTransportError('invalid_configuration') from None
    return actions, namespaces, endpoint


def _credentials(grant: DiagnosticGrant, vault: CredentialVault) -> tuple[str, str]:
    try:
        encoded = vault.decrypt(grant.encrypted_secret, grant.nonce, grant.id,
                                'diagnostic_kubernetes', grant.key_version)
        if len(encoded) > 128 * 1024:
            raise ValueError('invalid')
        secret = json.loads(encoded)
        if not isinstance(secret, dict) or set(secret) != {'token', 'ca_pem'}:
            raise ValueError('invalid')
        token, ca_pem = secret['token'], secret['ca_pem']
        if not isinstance(token, str) or not isinstance(ca_pem, str):
            raise ValueError('invalid')
    except (CredentialCryptoError, InvalidTag, ValueError, TypeError, RecursionError):
        raise KubernetesTransportError('credential_decrypt_failed') from None
    kubernetes_grants.validate_runtime_secret(grant, token, ca_pem)
    return token, ca_pem


def collect(
    asset: Asset, vault: CredentialVault, session: Session | None,
    guard: Callable[[], None] | None = None, expected_revision: int | None = None,
) -> dict[str, object]:
    deadline = time.monotonic() + TOTAL_SECONDS
    if guard is not None:
        guard()
    if session is None:
        raise alert_diagnostics.DiagnosticAuthorizationRequired(
            'Dedicated diagnostic authorization unavailable', expected_revision)
    try:
        grant = diagnostic_grants.require_grant(session, asset, expected_revision)
    except diagnostic_grants.DiagnosticAuthorizationError:
        raise alert_diagnostics.DiagnosticAuthorizationRequired(
            'Bound authorization unavailable', expected_revision) from None
    observation = _Observation(grant.revision)
    authorize = _deadline_guard(
        alert_diagnostics._authorization_guard(session, asset, grant.revision, guard), deadline)
    try:
        authorize()
        actions, namespaces, endpoint = _scope(asset, grant)
        groups = len(actions) * len(namespaces)
        observation.item_quota = MAX_ITEMS // groups
        observation.evidence_quota = (MAX_EVIDENCE_CHARS - METADATA_RESERVE) // groups
        token, ca_pem = _credentials(grant, vault)
        authorize()
        transport = KubernetesTransport(endpoint, ca_pem, token, deadline, authorize)
        _observe(transport, actions, namespaces, observation, authorize)
        authorize()
    except (alert_diagnostics.DiagnosticAuthorizationRequired,
            alert_diagnostics.DiagnosticReadInterrupted) as exc:
        exc.revision = grant.revision
        exc.evidence.update(observation.combined())
        raise
    except diagnostic_grants.DiagnosticAuthorizationError:
        raise alert_diagnostics.DiagnosticAuthorizationRequired(
            'Bound authorization unavailable', grant.revision, observation.combined()) from None
    except KubernetesTransportError as exc:
        observation.errors['collection'] = exc.code
    return _result(observation)


def _deadline_guard(authorize: Callable[[], None], deadline: float) -> Callable[[], None]:
    def bounded_authorize() -> None:
        authorize()
        if time.monotonic() >= deadline:
            raise KubernetesTransportError('timeout')
    return bounded_authorize


def _observe(transport: KubernetesTransport, actions: list[str], namespaces: list[str],
             observation: _Observation, authorize: Callable[[], None]) -> None:
    for namespace in namespaces:
        for action in actions:
            key = action + ':' + namespace
            scope = _ScopeEvidence(namespace)
            resources = ACTIONS[action]
            # Reserve omission counts so one resource cannot take space from a sibling.
            scope_overhead = len(_ScopeEvidence(namespace, omitted=dict.fromkeys(resources, MAX_ITEMS)).encode())
            evidence_quota = (observation.evidence_quota - scope_overhead) // len(resources)
            resource_quota = observation.item_quota // len(resources)
            for resource in resources:
                try:
                    _resource(transport, resource, key, scope, observation, authorize,
                              resource_quota, evidence_quota)
                except KubernetesTransportError as exc:
                    observation.errors[f'{key}:{resource}'] = exc.code
                authorize()


def _resource(transport: KubernetesTransport, resource: str, key: str, scope: _ScopeEvidence,
              observation: _Observation, authorize: Callable[[], None],
              resource_quota: int, evidence_quota: int) -> None:
    continuation = ''
    seen: set[str] = set()
    candidates: list[dict[str, object]] = []
    first_row = len(scope.rows)
    for page in range(MAX_PAGES):
        authorize()
        remaining = min(resource_quota - len(candidates), MAX_ITEMS - observation.items_read)
        if remaining <= 0:
            raise KubernetesTransportError('item_limit')
        document = transport.request(scope.namespace, resource, continuation, limit=min(50, remaining))
        authorize()
        items, continuation = project_list(document, resource, scope.namespace)
        if len(items) > remaining:
            raise KubernetesTransportError('item_limit')
        observation.items_read += len(items)
        candidates.extend(items)
        retained = _retain_rows(candidates, evidence_quota)
        scope.rows[first_row:] = retained
        if omitted := len(candidates) - len(retained):
            scope.omitted[resource] = omitted
            observation.errors[f'{key}:{resource}'] = 'evidence_limit'
        observation.store(key, scope)
        authorize()
        if not continuation:
            return
        if continuation in seen:
            raise KubernetesTransportError('pagination_loop')
        seen.add(continuation)
        if page == MAX_PAGES - 1:
            raise KubernetesTransportError('page_limit')


def _retain_rows(rows: list[dict[str, object]], budget: int) -> list[dict[str, object]]:
    retained = []
    for row in sorted(rows, key=_evidence_priority, reverse=True):
        size = len(json.dumps(row, ensure_ascii=True, separators=(',', ':'))) + 1
        if size <= budget:
            retained.append(row)
            budget -= size
    return retained


def _evidence_priority(row: dict[str, object]) -> int:
    if row['kind'] == 'Event':
        return 2 if row.get('type') == 'Warning' else 0
    if row['kind'] == 'Pod':
        phase = row.get('phase')
        if phase in ('Failed', 'Unknown'):
            return 3
        if phase == 'Pending' or (phase == 'Running' and (
            _count(row, 'ready_containers') < _count(row, 'container_count')
            or _condition_matches(row, ('Ready', 'ContainersReady'), ('False', 'Unknown'))
        )):
            return 2
        return 1 if phase == 'Running' and _count(row, 'restarts') else 0
    if (any(_count(row, field) > 0 for field in ('unavailableReplicas', 'numberUnavailable'))
        or _replicas_below(row, 'readyReplicas', 'replicas')
        or _replicas_below(row, 'numberReady', 'desiredNumberScheduled')
        or _condition_matches(row, ('Available', 'Progressing'), ('False', 'Unknown'))
        or _condition_matches(row, ('ReplicaFailure',), ('True',))):
        return 2
    return 0


def _count(row: dict[str, object], name: str) -> int:
    value = row.get(name)
    return value if isinstance(value, int) else 0


def _replicas_below(row: dict[str, object], ready: str, expected: str) -> bool:
    # Kubernetes omits zero ready counts for some workload kinds.
    return _count(row, ready) < _count(row, expected)


def _condition_matches(row: dict[str, object], types: tuple[str, ...], states: tuple[str, ...]) -> bool:
    conditions = row.get('conditions')
    return isinstance(conditions, list) and any(
        isinstance(condition, dict) and condition.get('type') in types and condition.get('status') in states
        for condition in conditions
    )


def _summary(observation: _Observation) -> str:
    if not observation.evidence:
        return '只读 K8s 采集失败，需管理员人工排查。'
    groups = [json.loads(encoded) for encoded in observation.evidence.values()]
    omitted = sum(sum(group.get('omitted', {}).values()) for group in groups)
    rows = [row for group in groups for row in group['items']]
    hints: dict[str, str] = {}
    for row in sorted(rows, key=_evidence_priority, reverse=True):
        if not _evidence_priority(row):
            break
        kind = row['kind']
        category = kind if kind in ('Pod', 'Event') else 'Workload'
        target = row.get('involved_object', row)
        name = target['name']
        reason = row.get('reason') or row.get('phase') or '副本或状态异常'
        if kind == 'Pod' and reason == 'Running':
            reason = '未就绪' if _evidence_priority(row) > 1 else '有重启记录'
        hints.setdefault(category, f"{row['namespace']}/{target['kind']}/{name} ({reason})")
    details = f'K8s 只读证据 {len(groups)} 组，保留 {len(rows)} 条'
    if omitted:
        details += f'，已省略 {omitted} 条已读取记录'
    if observation.errors:
        details += '，采集不完整'
    if hints:
        details += '。关注对象：' + '、'.join(hints.values())
    return details + '。根因与恢复需人工核实。'


def _result(observation: _Observation) -> dict[str, object]:
    status = 'failed' if not observation.evidence else 'partial' if observation.errors else 'completed'
    result = {'status': status, 'summary': _summary(observation), 'evidence': observation.combined()}
    if status == 'failed':
        code = next(iter(observation.errors.values()), 'transport_failed')
        code = code if code in FAILURE_CODES else 'transport_failed'
        result['error_code'] = code
        result['evidence']['error_code'] = code
    return result
