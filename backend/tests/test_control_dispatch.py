from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import update

from src.models.auth import AuthSession
from src.models.scan_task import ScanTask, ScanType, ScanStatus
from src.services import control_queue as queue, control_worker
from test_patch_fleets import Lab

pytest_plugins = ["test_patch_fleets"]

ROOT = '/api/v1/execution/control'


def heartbeat(target: Lab, pool: str = 'east') -> None:
    queue.heartbeat(target.db, pool, 'worker1')


def work(target: Lab, pool: str = 'east') -> bool:
    return control_worker.once(target.client.app.state, pool, 'worker1')


def register(target: Lab) -> dict:
    job = ScanTask(id=str(uuid4()), name='授权核查', scan_type=ScanType.COMPREHENSIVE,
                   status=ScanStatus.QUEUED, asset_ids=['east'], asset_snapshot=[{'name': 'east'}],
                   execution_log=[], findings=[], read_only=True)
    target.db.add(job)
    target.db.commit()
    return {'id': str(uuid4()), 'task_id': job.id, 'pool': 'east'}


def test_pool_isolation_idempotence_and_scope(lab: Lab) -> None:
    body = register(lab)
    assert lab.client.post(ROOT + '/reviews', json=body).status_code == 409
    heartbeat(lab)
    response = lab.client.post(ROOT + '/reviews', json=body)
    assert response.status_code == 202, response.text
    assert lab.client.post(ROOT + '/reviews', json=body).status_code == 409
    assert not work(lab, 'west')
    assert work(lab) and not work(lab)
    status = lab.client.get(ROOT).json()
    assert status['jobs'][0]['state'] == 'done' and status['jobs'][0]['worker'] == 'worker1'
    assert 'session_id' not in str(status)
    lab.db.expire_all()
    assert lab.db.get(ScanTask, body['task_id']).status == ScanStatus.QUEUED


def test_patch_wave_requires_live_worker_and_explicit_execution(lab: Lab) -> None:
    lab.create()
    lab.command('preview', pool='missing', code=409)
    heartbeat(lab)
    lab.command('preview', pool='east')
    assert not lab.reads and lab.get()['state'] == 'checking'
    assert work(lab) and lab.get()['state'] == 'ready' and not lab.writes
    lab.command('execute', pool='west', code=409)
    lab.command('execute', pool='east')
    assert lab.get()['state'] == 'running' and not lab.writes
    assert work(lab) and not work(lab)
    assert lab.writes == ['patch-asset', 'east'] and lab.get()['state'] == 'pending'
    assert lab.client.get(ROOT).json()['jobs'][0]['state'] == 'done'


def test_revoked_session_blocks_dispatch(lab: Lab) -> None:
    lab.create()
    heartbeat(lab)
    lab.command('preview', pool='east')
    lab.db.execute(update(AuthSession).values(revoked_at=datetime.now(timezone.utc)))
    lab.db.commit()
    assert work(lab) and not lab.reads
    assert not work(lab)


def test_no_replay_if_runner_lost_after_claim(lab: Lab) -> None:
    heartbeat(lab)
    lab.create()
    lab.command('preview', pool='east')
    claimed = queue.claim(lab.db, 'east', 'worker1')
    assert claimed is not None and not work(lab)
    assert not lab.writes and not lab.reads


def test_embedded_worker_requires_explicit_ticket(lab: Lab) -> None:
    runtime = lab.client.app.state
    entry = register(lab)
    assert not control_worker.embedded_tick(runtime)
    status = lab.client.get(ROOT).json()
    assert any(w['pool'] == 'platform' for w in status['workers'])
    assert not status['jobs']
    assert lab.client.post(ROOT + '/reviews', json={**entry, 'pool': 'platform'}).status_code == 202
    assert control_worker.embedded_tick(runtime)
    assert not control_worker.embedded_tick(runtime)
    assert lab.client.get(ROOT).json()['jobs'][0]['state'] == 'done'
    assert lab.db.get(ScanTask, entry['task_id']).status == ScanStatus.QUEUED
