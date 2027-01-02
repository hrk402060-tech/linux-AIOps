import json
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from src.services import kubernetes_transport as transport
from test_diagnostic_grants import login_role
from test_kubernetes_diagnostics import collection, response, run_collection  # noqa: F401
from test_kubernetes_grants import payload


def node(name: str = 'east-1.lab') -> dict:
    return {'kind': 'Node', 'apiVersion': 'v1', 'metadata': {'name': name, 'labels': {'secret': 'private'}},
            'status': {'addresses': [{'address': 'private'}], 'conditions': [
                {'type': 'Ready', 'status': 'False', 'message': 'private'},
                {'type': 'DiskPressure', 'status': 'True', 'reason': 'private'}]}}


def test_fixed_node_transport() -> None:
    link = Mock()
    link.getresponse.return_value = response(node())
    with patch.object(transport.ssl, 'create_default_context'), patch.object(
        transport.http.client, 'HTTPSConnection', return_value=link,
    ):
        client = transport.KubernetesTransport('https://192.0.2.20', 'ca', 'token',
                                               transport.time.monotonic() + 40, Mock())
        for bad in ('../secret', 'nodes?', 'bad..name', 'n/pods', '*', ''):
            with pytest.raises(transport.KubernetesTransportError):
                client.node(bad)
        assert client.node('east-1.lab') == node()
    assert link.request.call_count == 1
    assert link.request.call_args.args == ('GET', '/api/v1/nodes/east-1.lab')


def test_collect_nodes_once_partial_and_redacted(collection: tuple) -> None:  # noqa: F811
    grant, _, remote = collection
    grant.action_ids += ['kubernetes.nodes']
    grant.kubernetes_config.update(namespaces=['production', 'apps'], node_names=['east-1.lab', 'east-2'])
    remote.node.side_effect = [node(), transport.KubernetesTransportError('http_forbidden')]
    remote.request.return_value = {'kind': 'PodList', 'items': []}
    result = run_collection(collection)
    assert result['status'] == 'partial' and remote.node.call_count == remote.request.call_count == 2
    assert 'east-1.lab' in result['summary'] and 'private' not in json.dumps(result)
    assert 'DiskPressure' in str(result) and 'http_forbidden' in str(result)


@pytest.mark.parametrize('data', [node('other'), {**node(), 'kind': 'Pod'}, {**node(), 'status': {}},
                                  {**node(), 'metadata': {'name': 'east-1.lab', 'namespace': 'ops'}}])
def test_identity_or_status_mismatch_fails(collection: tuple, data: dict) -> None:  # noqa: F811
    grant, _, remote = collection
    grant.action_ids = ['kubernetes.nodes']
    grant.kubernetes_config.update(namespaces=[], node_names=['east-1.lab'])
    remote.node.return_value = data
    result = run_collection(collection)
    assert result['status'] == 'failed' and result['error_code'] == 'invalid_response'
    remote.request.assert_not_called()


def test_names_required_and_preserved_for_renewal(client: TestClient, database_session: Session) -> None:
    data = {**payload(client), 'namespaces': [], 'action_ids': ['kubernetes.nodes']}
    login_role(client, database_session, 'admin')
    root = '/api/v1/diagnostic-grants'
    for invalid in ([], ['*'], ['x', 'x'], ['x/y'], ['a..b'], ['a'] * 5):
        assert client.post(root, json={**data, 'node_names': invalid}).status_code == 422
    created = client.post(root, json={**data, 'node_names': ['east-1.lab']})
    assert created.status_code == 201 and created.json()['effective_status'] == 'active'
    url = f"{root}/{data['asset_id']}/renew"
    body = {'token': str(data['token']).rsplit('.', 1)[0] + '.new', 'expected_revision': 1,
            'confirmation': 'cluster-demo', 'reason': 'rotate token',
            'expires_at': (datetime.now(timezone.utc) + timedelta(hours=36)).isoformat()}
    with patch.object(transport.KubernetesTransport, 'node', side_effect=[node('other'), node()]) as request:
        assert client.post(url, json=body).status_code == 400
        renewed = client.post(url, json=body)
    assert renewed.status_code == 200 and renewed.json()['kubernetes_config']['node_names'] == ['east-1.lab']
    assert [call.args for call in request.call_args_list] == [('east-1.lab',)] * 2
