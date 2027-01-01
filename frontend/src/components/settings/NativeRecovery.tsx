import { useLayoutEffect, useRef, useState } from 'react';
import { Alert, Button, Input, Modal, Table, Tag, Typography } from 'antd';
import { Archive, DatabaseBackup, RefreshCw, Repeat2, RotateCcw } from 'lucide-react';
import { getNativeRecovery, submitRecovery, type RecoveryAction, type RecoveryPoint,
  type RecoveryRequest, type RecoveryState } from '../../api/nativeRecovery';
import { denyResource, invalidateResource, resourceGeneration } from '../../hooks/resourceStore';
import { useResource, useViewVisible } from '../../hooks/useResource';
import { formatPlatformDateTime } from '../../utils/platformPreferences';
import { LastSuccessfulRead } from '../ResourceFailure';

const queryKey = ['platform-maintenance', 'recovery'] as const;
const labels = { backup: '申请原生备份', restore: '准备恢复', switch: '申请切换', revert: '申请回切' };
const names = { backup: '原生备份', restore: '准备候选库', switch: '切换到候选库', revert: '回切原库' };
const phases = { ready: '可备份或恢复', prepared: '候选库已就绪', switched: '已切换', detached: '站点已停用', failed: '维护异常' };
const icons = { backup: Archive, restore: DatabaseBackup, switch: Repeat2, revert: RotateCcw };
const status = (e: unknown) => e instanceof Error && 'status' in e ? Number(e.status) : undefined;
const denied = (e: unknown) => [401, 403, 404, 410].includes(status(e) ?? 0);

function permitted(data: RecoveryState, action: RecoveryAction, target: string | null): boolean {
  if (data.requested) return false;
  switch (action) {
    case 'backup': return target === null && (data.phase === 'ready' || data.phase === 'switched');
    case 'restore': return data.phase === 'ready' && data.points.some(point => point.id === target);
    case 'switch': return data.phase === 'prepared' && !!target && data.candidate === target;
    case 'revert': return data.phase === 'switched' && !!target && data.previous === target;
  }
}

function Confirmation({ choice, disabled, busy, cancel, send }: {
  choice: RecoveryRequest; disabled: boolean; busy: boolean; cancel: () => void; send: (text: string) => void;
}) {
  const [text, setText] = useState('');
  const expected = choice.target ?? 'backup';
  const switching = choice.action === 'switch' || choice.action === 'revert';
  return <Modal open title={labels[choice.action]} okText="提交申请" cancelText="取消"
    onCancel={cancel} onOk={() => send(text)} confirmLoading={busy} closable={!busy} keyboard={!busy}
    cancelButtonProps={{ disabled: busy }} okButtonProps={{ danger: switching, disabled: disabled || text !== expected }}>
    <p>提交后由运维人员在服务器维护窗口执行。</p>
    {choice.action === 'backup' && <p>原生备份期间会暂停写入，请先安排维护窗口。</p>}
    {choice.action === 'restore' && <p>从此恢复点创建独立候选库。核验后仍需单独申请切换。</p>}
    {switching && <Alert type="warning" showIcon message="切换会中断访问，请在完成后重新登录。"
      description="两端写入不会合并。切换后新增的数据只保存在当时使用的数据库中，请先核对两端差异。" />}
    <p style={{ overflowWrap: 'anywhere' }}>手动输入{choice.target ? '完整目标编号' : '确认词'}：<code>{expected}</code></p>
    <Input aria-label="原生恢复操作确认" autoComplete="off" disabled={busy} value={text} spellCheck={false}
      maxLength={64} onChange={event => setText(event.target.value)} />
  </Modal>;
}

type StateProps = { data: RecoveryState; blocked: boolean; failedRead: boolean; refresh: () => Promise<void> };

function useApproval({ data, blocked, failedRead }: StateProps) {
  const [choice, setChoice] = useState<RecoveryRequest>();
  const [message, setMessage] = useState('');
  const [sent, setSent] = useState(false);
  const [busy, setBusy] = useState(false);
  const flight = useRef(false);
  const [session] = useState(resourceGeneration);
  const mounted = useRef(false);
  const active = () => session === resourceGeneration() && mounted.current;
  useLayoutEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  useLayoutEffect(() => {
    if (failedRead || (choice && !permitted(data, choice.action, choice.target))) setChoice(undefined);
  }, [choice, data, failedRead]);
  const disabled = blocked || busy || sent || !!data.requested;
  const send = async (confirmation: string) => {
    if (!active() || flight.current || disabled || !choice || document.hidden || !navigator.onLine
      || confirmation !== (choice.target ?? 'backup') || !permitted(data, choice.action, choice.target)) return;
    flight.current = true;
    setBusy(true); setMessage('');
    try {
      await submitRecovery({ ...choice, revision: data.revision, confirmation });
      if (active()) setSent(true);
    } catch (cause) {
      if (!active()) return;
      if (cause instanceof Error && denied(cause)) { denyResource(queryKey[0], cause); return; }
      setMessage(status(cause) === 409 ? '状态已变化，请核对最新恢复点。'
        : status(cause) === 422 ? '申请未通过校验，请核对操作和目标。' : '提交结果未确认，请刷新核对，勿重复提交。');
      invalidateResource(queryKey);
    } finally {
      flight.current = false;
      if (active()) { setChoice(undefined); setBusy(false); }
    }
  };
  return { choice, disabled, busy, sent, message, send, setChoice };
}

function RecoveryControls(props: StateProps) {
  const { data } = props;
  const request = useApproval(props);
  const action = (kind: RecoveryAction, target: string | null) => {
    const Icon = icons[kind];
    return <Button disabled={request.disabled || !permitted(data, kind, target)} icon={<Icon size={15} />}
      onClick={() => request.setChoice({ action: kind, target })}>{labels[kind]}</Button>;
  };
  const standby = data.phase === 'prepared' ? data.candidate : data.phase === 'switched' ? data.previous : null;
  return <>
    <div className="settings-job-actions">
      <Tag color={['failed', 'detached'].includes(data.phase) ? 'warning' : 'blue'}>{phases[data.phase]}</Tag>
      {data.phase !== 'prepared' && action('backup', null)}
      {standby && action(data.phase === 'prepared' ? 'switch' : 'revert', standby)}
      <Button aria-label="刷新原生恢复点" icon={<RefreshCw size={16} />} disabled={request.busy}
        loading={props.blocked && !props.failedRead} onClick={() => void props.refresh()} />
      {standby && <span style={{ overflowWrap: 'anywhere' }}>{data.phase === 'prepared' ? '候选库' : '原库'}：<code>{standby}</code></span>}
    </div>
    {!props.failedRead && (data.requested ? <Alert type="info" showIcon message={`${names[data.requested.action]}申请待运维执行`}
      description={data.requested.target && <code style={{ overflowWrap: 'anywhere' }}>{data.requested.target}</code>} />
      : request.sent ? <Alert type="info" showIcon message="申请已受理，正在核对最新状态。" />
      : request.message && <Alert type="warning" showIcon message={request.message} />)}
    <Table<RecoveryPoint> rowKey="id" size="small" scroll={{ x: 710 }} dataSource={data.points}
      pagination={{ pageSize: 5, hideOnSinglePage: true, showSizeChanger: false }}
      locale={{ emptyText: '暂无原生恢复点' }} columns={[
        { title: '恢复点编号', dataIndex: 'id', render: (value: string) => <code>{value}</code> },
        { title: '备份时间', dataIndex: 'created_at', render: (value: string) => formatPlatformDateTime(value) },
        { title: '表数', dataIndex: 'tables', align: 'right' },
        { title: '记录数', dataIndex: 'rows', align: 'right' },
        { title: '操作', render: (_, point) => action('restore', point.id) },
      ]} />
    {request.choice && <Confirmation choice={request.choice} disabled={request.disabled} busy={request.busy}
      cancel={() => { if (!request.busy) request.setChoice(undefined); }} send={text => void request.send(text)} />}
  </>;
}

export function NativeRecovery() {
  const visible = useViewVisible();
  const [session] = useState(resourceGeneration);
  const enabled = visible && session === resourceGeneration();
  const query = useResource(queryKey, getNativeRecovery, { enabled, volatile: true, staleMs: 0,
    maxAgeMs: 60_000, pollMs: value => !value ? 0 : value.requested ? 5000 : 30_000 });
  if (!enabled || status(query.error) === 404 || status(query.error) === 410) return null;
  const data = query.data;
  return <section className="settings-section" aria-label="PostgreSQL 原生恢复">
    <h3>PostgreSQL 原生恢复</h3>
    <Typography.Text type="secondary">原生恢复点与 .aiops 加密备份分开管理。申请需由运维人员在服务器执行。</Typography.Text>
    {query.error && <Alert showIcon type={data ? 'warning' : 'error'}
      message={data ? '原生恢复点刷新失败，已保留上次数据' : '原生恢复点读取失败'}
      description={<>{query.error.message}{data && <LastSuccessfulRead updatedAt={query.updatedAt} />}</>}
      action={!data && <Button onClick={() => void query.refresh()}>重新读取恢复点</Button>} />}
    {query.loading && <p role="status">正在核对原生恢复点…</p>}
    {data && <RecoveryControls key={`${data.revision}:${!!data.requested}`} data={data} blocked={query.refreshing || !!query.error}
      failedRead={!!query.error} refresh={query.refresh} />}
  </section>;
}
