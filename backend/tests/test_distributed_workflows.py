from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from test_execution_nodes import ROOT, admin, register, rpc, submit  # noqa: F401

FLOWS = '/api/v1/automation-workflows'
OK = {'http_status': 200, 'latency_ms': 8}


def plan(client: TestClient) -> tuple[str, str]:
    identifier = str(uuid4())
    data = {'id': identifier, 'name': '上线前检查', 'steps': [
        {'id': 'app', 'label': '订单服务', 'kind': 'distributed', 'depends_on': [],
         'task': {'pool': 'ops', 'kind': 'business', 'alias': 'orders'}},
        {'id': 'verify', 'label': '管理员确认', 'kind': 'manual', 'depends_on': ['app']},
        {'id': 'failure', 'label': '异常检查', 'kind': 'manual', 'depends_on': ['app'], 'when': 'failure'},
    ]}
    created = client.post(FLOWS, json=data)
    assert created.status_code == 201, created.text
    url = FLOWS + '/' + identifier + '/commands'
    started = client.post(url, json={'action': 'start', 'version': 1})
    assert started.status_code == 200, started.text
    return url, started.json()['run']['jobs']['app']


@pytest.mark.parametrize('status,branch', [(200, 'verify'), (503, 'failure')])
def test_gate_uses_current_receipt_only(admin: TestClient, status: int, branch: str) -> None:  # noqa: F811
    node = register(admin, 'one')
    rpc(admin, node, businesses=['orders'])
    url, task_id = plan(admin)
    check = {'action': 'collect', 'step_id': 'app', 'version': 2}
    assert admin.post(url, json=check).status_code == 409
    assert rpc(admin, node, businesses=['other']).json() is None
    job = rpc(admin, node, businesses=['orders']).json()
    assert job['id'] == task_id and job['alias'] == 'orders'
    auth = {'id': task_id, 'lease': job['lease']}
    assert rpc(admin, node, 'complete', **auth, result={'state': 'active'}).status_code == 422
    assert rpc(admin, node, 'complete', **auth, result={**OK, 'http_status': status}).status_code == 200
    done = admin.post(url, json=check)
    assert done.status_code == 200, done.text
    assert done.json()['run']['states'][branch] == 'ready'
    assert task_id in done.json()['run']['events'][0]['message']
    assert admin.post(url, json=check).status_code == 409
    assert admin.post(url, json={'action': 'confirm', 'version': 3, 'step_id': branch}).status_code == 200
    second = admin.post(url, json={'action': 'start', 'version': 4}).json()['run']['jobs']['app']
    assert second != task_id
    assert admin.post(url, json={'action': 'cancel', 'version': 5}).status_code == 200
    assert rpc(admin, node, businesses=['orders']).json() is None
    assert admin.get(ROOT).json()['active'] == 0


def test_independent_batch_result(admin: TestClient) -> None:  # noqa: F811
    node = register(admin, 'one')
    rpc(admin, node, batches=['billing'])
    result = submit(admin, kind='batch', alias='billing')
    job = rpc(admin, node, batches=['billing']).json()
    auth = {'id': result['id'], 'lease': job['lease']}
    assert rpc(admin, node, 'complete', **auth, result={'batch_state': 'stale', 'age_seconds': 1000}).json() == {
        'state': 'failed'}
    assert admin.get(ROOT).json()['jobs'][0]['error'] == 'batch_stale'
