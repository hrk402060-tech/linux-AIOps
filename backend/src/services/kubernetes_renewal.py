"""Replace an existing read-only token without changing its scope."""
import json
import re
import time
from collections.abc import Callable
from datetime import datetime, timezone

from cryptography.exceptions import InvalidTag
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.models.asset import Asset, AssetLifecycleStatus
from src.models.diagnostic_grant import DiagnosticGrant
from src.schemas.kubernetes_grant import KubernetesGrantInput, KubernetesGrantRenewal
from src.services import diagnostic_grants as grants
from src.services import kubernetes_grants as kubernetes
from src.services.crypto import CredentialVault
from src.services.kubernetes_diagnostics import ACTIONS
from src.services.kubernetes_projection import project_list, project_node
from src.services.kubernetes_transport import KubernetesTransport, KubernetesTransportError


def _scope(session: Session, asset_id: str, renewal: KubernetesGrantRenewal,
           *, lock: bool = False) -> tuple[DiagnosticGrant, Asset]:
    query = select(DiagnosticGrant, Asset).join(Asset, Asset.id == DiagnosticGrant.asset_id).where(
        DiagnosticGrant.asset_id == asset_id, DiagnosticGrant.kind == 'kubernetes',
        DiagnosticGrant.enabled.is_(True), Asset.lifecycle_status == AssetLifecycleStatus.ENABLED)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    row = session.execute(query).one_or_none()
    if not row or kubernetes.effective_status(*row) not in {'active', 'expired'}:
        raise grants.DiagnosticGrantInvalid('当前 Kubernetes 授权不可续期')
    grant, asset = row
    if grant.revision != renewal.expected_revision:
        raise grants.DiagnosticGrantConflict('授权已变化，请刷新后重试')
    grants._confirmation(asset, renewal)
    if renewal.expires_at <= max(grants._utc(grant.expires_at), datetime.now(timezone.utc)):
        raise grants.DiagnosticGrantInvalid('新有效期必须晚于现在及原有效期')
    return grant, asset


def _trusted_ca(grant: DiagnosticGrant, payload: KubernetesGrantInput,
                vault: CredentialVault, token: str) -> str:
    try:
        secret = json.loads(vault.decrypt(grant.encrypted_secret, grant.nonce, grant.id,
                                          kubernetes.SECRET_TYPE, grant.key_version))
        old_token, ca = secret['token'], secret['ca_pem']
        if not isinstance(old_token, str) or not old_token or not isinstance(ca, str):
            raise ValueError('Invalid credential')
    except (InvalidTag, ValueError, TypeError, KeyError, RecursionError):
        raise grants.DiagnosticGrantInvalid('现有凭据不可用，请重新配置授权') from None
    if token == old_token:
        raise grants.DiagnosticGrantInvalid('续期必须提供新的专用 Token')
    if (token in payload.reason or old_token in payload.reason
            or re.search(r'(?:eyJ|e30)[\w-]*\.[\w-]+\.[\w-]+', payload.reason)):
        raise grants.DiagnosticGrantInvalid('续期原因不能包含凭据')
    fingerprint = kubernetes._validate_secret(payload, token, ca)
    if fingerprint != grant.kubernetes_config.get('ca_fingerprint'):
        raise grants.DiagnosticGrantInvalid('现有 CA 校验失败，请重新配置授权')
    return ca


def renew(session: Session, asset_id: str, renewal: KubernetesGrantRenewal,
          vault: CredentialVault, operator: str) -> DiagnosticGrant:
    grant, asset = _scope(session, asset_id, renewal)
    identifier, original_host = grant.id, asset.host
    config = grant.kubernetes_config
    payload = KubernetesGrantInput.model_validate({
        **{key: config.get(key) for key in ('endpoint', 'service_account_namespace',
                                             'service_account_name', 'namespaces')},
        **renewal.model_dump(), 'asset_id': asset_id, 'kind': 'kubernetes',
        'node_names': config.get('node_names', []),
        'action_ids': grant.action_ids, 'rbac_confirmed': True,
    })
    ca = _trusted_ca(grant, payload, vault, renewal.token)

    def check(current: Session, *, lock: bool = False) -> None:
        try:
            item, target = _scope(current, asset_id, renewal, lock=lock)
        except grants.DiagnosticGrantInvalid:
            raise grants.DiagnosticGrantConflict('授权或资产已变化，请刷新后重试') from None
        if (item.id != identifier or target.host != original_host or item.kubernetes_config != config
                or item.action_ids != payload.action_ids):
            raise grants.DiagnosticGrantConflict('授权范围已变化，请刷新后重试')

    # Never hold a row lock over the network. A new transaction sees intervening revocations.
    def authorize() -> None:
        with Session(session.get_bind()) as fresh:
            check(fresh)

    _verify(payload, renewal.token, ca, authorize)
    encrypted, nonce = vault.encrypt(json.dumps({'token': renewal.token, 'ca_pem': ca}),
                                     identifier, kubernetes.SECRET_TYPE)
    check(session, lock=True)
    values = dict(encrypted_secret=encrypted, nonce=nonce, key_version=vault.key_version,
                  expires_at=renewal.expires_at, revision=renewal.expected_revision + 1,
                  operator=operator, updated_at=datetime.now(timezone.utc))
    return kubernetes._save(session, grant, identifier, asset_id, values, payload, operator, renewal=True)


def _verify(payload: KubernetesGrantInput, token: str, ca: str, authorize: Callable[[], None]) -> None:
    try:
        client = KubernetesTransport(payload.endpoint, ca, token, time.monotonic() + 12, authorize)
        for name in payload.node_names:
            authorize()
            project_node(client.node(name), name)
        for namespace in payload.namespaces:
            for action in payload.action_ids:
                for resource in ACTIONS.get(action, ()):
                    authorize()
                    rows, _ = project_list(client.request(namespace, resource, limit=1), resource, namespace)
                    if len(rows) > 1:
                        raise KubernetesTransportError('invalid_response')
    except KubernetesTransportError:
        raise grants.DiagnosticGrantInvalid('无法用新 Token 验证现有只读范围，原授权已保留') from None
