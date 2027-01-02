from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.models.auth import User
from src.services import workflow_autorun
from test_execution_nodes import admin, register, rpc  # noqa: F401

ROOT = '/api/v1/automation-workflows'


def start(client: TestClient, auto: bool = True) -> tuple[dict, str]:
    node = register(client, 'runner')
    rpc(client, node, businesses=['orders'])
    task = {'kind': 'business', 'pool': 'ops', 'alias': 'orders', 'auto_collect': auto}
    flow = {'name': 'Orders', 'id': str(uuid4()), 'steps': [
        {'id': 'first', 'label': '订单服务', 'kind': 'distributed', 'depends_on': [], 'task': task},
        {'id': 'next', 'label': '再次核对', 'kind': 'distributed', 'depends_on': ['first'], 'task': task},
        {'id': 'failure', 'label': '人工处理', 'kind': 'manual', 'depends_on': ['first'], 'when': 'failure'},
    ]}
    result = client.post(ROOT, json=flow)
    assert result.status_code == 201, result.text
    url = ROOT + '/' + flow['id']
    assert client.post(url + '/commands', json={'action': 'start', 'version': 1}).status_code == 200
    return node, url


def complete(client: TestClient, node: dict, code: int = 204) -> None:
    task = rpc(client, node, businesses=['orders']).json()
    data = {'http_status': code, 'latency_ms': 5}
    assert rpc(client, node, 'complete', id=task['id'], lease=task['lease'], result=data).status_code == 200


def advance(client: TestClient) -> None:
    workflow_autorun.tick(client.app.state.session_factory, True)


def test_receipt_drives_next_task_once_across_sessions(admin: TestClient) -> None:  # noqa: F811
    node, url = start(admin)
    advance(admin)
    assert admin.get(url).json()['version'] == 2
    complete(admin, node)
    advance(admin)
    advance(admin)
    first = admin.get(url).json()
    assert first['version'] == 3 and len(first['run']['jobs']) == 2
    complete(admin, node)
    advance(admin)
    last = admin.get(url).json()
    assert last['run']['status'] == 'completed' and len(last['run']['events']) == 2
    assert rpc(admin, node, businesses=['orders']).json() is None


def test_failure_leaves_manual_branch_for_operator(admin: TestClient) -> None:  # noqa: F811
    node, url = start(admin)
    complete(admin, node, 503)
    advance(admin)
    state = admin.get(url).json()['run']
    assert state['states'] == {'first': 'failed', 'next': 'skipped', 'failure': 'ready'}
    assert state['status'] == 'waiting'


@pytest.mark.parametrize('reason', ['cancel', 'revoke', 'manual'])
def test_no_implicit_replay(admin: TestClient, database_session: Session, reason: str) -> None:  # noqa: F811
    node, url = start(admin, auto=reason != 'manual')
    complete(admin, node)
    if reason == 'cancel':
        assert admin.post(url + '/commands', json={'action': 'cancel', 'version': 2}).status_code == 200
    if reason == 'revoke':
        user = database_session.scalar(select(User).where(User.username == 'worker-manager'))
        user.access_revision += 1
        database_session.commit()
    advance(admin)
    assert len(admin.get(url).json()['run']['jobs']) == 1
    assert rpc(admin, node, businesses=['orders']).json() is None
