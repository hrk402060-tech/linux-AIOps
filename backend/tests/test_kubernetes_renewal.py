import json
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from src.models.asset import Asset, AssetLifecycleStatus
from src.models.diagnostic_grant import DiagnosticGrant
from src.services import diagnostic_grants
from src.services.kubernetes_transport import KubernetesTransportError, RESOURCE_KINDS
from test_diagnostic_grants import login_role
from test_kubernetes_grants import payload


@pytest.fixture
def renewal(client: TestClient, database_session: Session) -> tuple[str, dict, dict, dict]:
    data = payload(client)
    data.update(namespaces=['production', 'monitoring'],
                action_ids=['kubernetes.pods', 'kubernetes.events', 'kubernetes.workloads'])
    path = f"/api/v1/diagnostic-grants/{data['asset_id']}"
    assert client.post(path + '/renew', json={}).status_code == 403
    login_role(client, database_session, 'admin')
    created = client.post('/api/v1/diagnostic-grants', json=data)
    assert created.status_code == 201
    body = {'token': str(data['token']).rsplit('.', 1)[0] + '.replacement',
            'expected_revision': 1, 'confirmation': ' cluster-demo ', 'reason': 'rotate token',
            'expires_at': (datetime.now(timezone.utc) + timedelta(hours=36)).isoformat()}
    return path, data, created.json(), body


def page(namespace: str, resource: str, *, limit: int) -> dict:
    assert limit == 1
    return {'kind': RESOURCE_KINDS[resource] + 'List', 'items': []}


def test_due_filter_respects_asset_visibility_status_and_scope(
    client: TestClient, database_session: Session, renewal: tuple,
) -> None:
    _, data, _, _ = renewal
    url = '/api/v1/diagnostic-grants?renewal_due=true'
    assert client.get(url).json()['total'] == 0
    grant = database_session.scalar(select(DiagnosticGrant))
    grant.expires_at = datetime.now(timezone.utc) + timedelta(hours=5)
    database_session.commit()
    assert client.get(url + '&asset_id=other').json()['total'] == 0
    assert client.get(url + '&limit=1').json()['items'][0]['asset_id'] == data['asset_id']
    assert diagnostic_grants.list_grants(database_session, 0, 50, None, set(), renewal_due=True)['total'] == 0
    grant.expires_at = datetime.now(timezone.utc) - timedelta(minutes=5)
    database_session.commit()
    assert client.get(url).json()['total'] == 1
    asset = database_session.get(Asset, data['asset_id'])
    asset.host = '192.0.2.99'
    database_session.commit()
    assert client.get(url).json()['total'] == 0
    asset.host = grant.host
    asset.lifecycle_status = AssetLifecycleStatus.DISABLED
    database_session.commit()
    assert client.get(url).json()['total'] == 0
    asset.lifecycle_status = AssetLifecycleStatus.ENABLED
    grant.enabled = False
    database_session.commit()
    assert client.get(url).json()['total'] == 0
    assert client.get('/api/v1/diagnostic-grants').json()['total'] == 1


@pytest.mark.parametrize('expired', [False, True])
def test_renew_inherits_scope_and_probes_every_resource(
    client: TestClient, database_session: Session, renewal: tuple, expired: bool,
) -> None:
    path, data, created, body = renewal
    grant = database_session.scalar(select(DiagnosticGrant))
    if expired:
        grant.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        database_session.commit()
    with patch('src.services.kubernetes_transport.KubernetesTransport.request', side_effect=page) as request:
        response = client.post(path + '/renew', json=body)
        assert response.status_code == 200, response.text
        assert client.post(path + '/renew', json=body).status_code == 409
    assert [call.args for call in request.call_args_list] == [
        (ns, resource) for ns in data['namespaces'] for resource in RESOURCE_KINDS
    ]
    renewed = response.json()
    assert renewed['revision'] == 2 and renewed['effective_status'] == 'active'
    for key in ('kubernetes_config', 'action_ids', 'ca_fingerprint'):
        assert renewed[key] == created[key]
    database_session.refresh(grant)
    secret = client.app.state.credential_vault.decrypt(
        grant.encrypted_secret, grant.nonce, grant.id, 'diagnostic_kubernetes', grant.key_version)
    assert json.loads(secret) == {'token': body['token'], 'ca_pem': data['ca_pem'].strip()}
    audit = client.get(path + '/audit')
    assert audit.json()['items'][0]['action'] == 'renewed'
    for value in (data['token'], data['ca_pem'], body['token']):
        assert value not in response.text + audit.text


def test_renew_rejects_scope_and_secret_leaks_before_connecting(client: TestClient, renewal: tuple) -> None:
    path, data, _, body = renewal
    with patch('src.services.kubernetes_transport.KubernetesTransport.request') as request:
        for change, expected in [
            ({'confirmation': 'wrong'}, 400), ({'expires_at': data['expires_at']}, 400),
            ({'token': data['token']}, 400), ({'namespaces': ['*']}, 422),
            ({'reason': 'rotate ' + body['token']}, 400), ({'reason': data['token']}, 400),
            ({'action_ids': []}, 422), ({'token': {'secret': 'DO-NOT-ECHO'}}, 422),
        ]:
            result = client.post(path + '/renew', json={**body, **change})
            assert result.status_code == expected, result.text
            assert all(value not in result.text for value in (data['token'], body['token'], 'DO-NOT-ECHO'))
        assert client.post(path + '/revoke', json={
            'expected_revision': 1, 'confirmation': 'cluster-demo', 'reason': 'revoke test grant',
        }).status_code == 200
        assert client.post(path + '/renew', json={**body, 'expected_revision': 2}).status_code == 400
        request.assert_not_called()


@pytest.mark.parametrize('failure', [
    KubernetesTransportError('http_forbidden'), KubernetesTransportError('timeout'),
    {'kind': 'SecretList', 'items': []}, {'kind': 'EventList', 'items': [{}, {}]},
])
def test_failed_probe_preserves_credential(client: TestClient, database_session: Session,
                                           renewal: tuple, failure: object) -> None:
    path, _, _, body = renewal
    grant = database_session.scalar(select(DiagnosticGrant))
    original = grant.encrypted_secret
    with patch('src.services.kubernetes_transport.KubernetesTransport.request',
               side_effect=[page('production', 'pods', limit=1), failure]) as request:
        result = client.post(path + '/renew', json=body)
        assert result.status_code == 400 and body['token'] not in result.text
        assert request.call_count == 2
    database_session.refresh(grant)
    assert grant.encrypted_secret == original and grant.revision == 1
    assert 'renewed' not in client.get(path + '/audit').text


@pytest.mark.parametrize('change,after', [
    ('revoke', 1), ('disable', 1), ('address', 1), ('rename', 10), ('revoke', 10),
])
def test_scope_change_during_probe_stops_renewal(
    client: TestClient, database_session: Session, renewal: tuple, change: str, after: int,
) -> None:
    path, _, _, body = renewal
    original = database_session.scalar(select(DiagnosticGrant.encrypted_secret))
    mutation = {
        'revoke': update(DiagnosticGrant).values(enabled=False, revision=2),
        'disable': update(Asset).values(lifecycle_status=AssetLifecycleStatus.DISABLED),
        'address': update(Asset).values(host='192.0.2.99'),
        'rename': update(Asset).values(name='other'),
    }[change]

    def probe(namespace: str, resource: str, *, limit: int) -> dict:
        if request.call_count == after:
            with client.app.state.session_factory() as other:
                other.execute(mutation)
                other.commit()
        return page(namespace, resource, limit=limit)

    request = Mock(side_effect=probe)
    with patch('src.services.kubernetes_transport.KubernetesTransport.request', request):
        assert client.post(path + '/renew', json=body).status_code == 409
    assert request.call_count == after
    assert database_session.scalar(select(DiagnosticGrant.encrypted_secret)) == original
    assert 'renewed' not in client.get(path + '/audit').text
