import { useEffect, useRef, useState } from 'react';
import { Alert, Button, Input, Modal, Pagination, Popconfirm, Space, Table, Tag, Typography } from 'antd';
import { Ban, Check, KeyRound, Plus, RefreshCw, Server, X } from 'lucide-react';
import { ApiError } from '../api/client';
import { executionDomain, getInventory, kinds, states, submitAction, type Agent, type RunnerJob } from '../api/executionNodes';
import { resourceGeneration, denyResource } from '../hooks/resourceStore';
import { useResource } from '../hooks/useResource';
import { formatPlatformDateTime } from '../utils/platformPreferences';
import { ExecutionDispatch } from './ExecutionDispatch';
import { ControlReview } from './ControlPool';

const failures: Record<string, string> = {
  business_unhealthy: '业务健康检查失败', batch_stale: '业务回执超时', batch_failed: '业务批次失败',
  unavailable: '目标不可用', not_configured: '本机未配置', changed: '文件发生变化', not_active: '服务未运行',
  lease_exhausted: '领取次数已达上限', permission_revoked: '派发账号权限失效', node_disabled: '节点已停用',
  digest_mismatch: '归档摘要不匹配', queue_timeout: '任务超时', timeout: '本机检查超时', execution_failed: '检查失败',
};
const label = /^[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}$/;

function resultText(job: RunnerJob) {
  if (job.kind === 'business' && job.result) return `HTTP ${job.result.http_status} · ${job.result.latency_ms} ms`;
  if (job.kind === 'batch' && job.result) return `${failures[job.error ?? ''] ?? '成功'} · ${job.result.age_seconds} 秒前`;
  if (job.error) return failures[job.error] ?? '未通过';
  if (!job.result) return '—';
  const data = job.result;
  if (job.kind === 'host') return `内存 ${data.memory_percent}% · 根分区 ${data.disk_percent}% · 负载 ${data.load_1m}`;
  if (job.kind === 'archive') return `${data.verified ? '一致' : '不匹配'} · ${data.bytes} 字节`;
  return data.state ?? '未知';
}

function Panel({ scope }: { scope: string }) {
  const [page, setPage] = useState(1);
  const [pool, setPool] = useState('');
  const [name, setName] = useState('');
  const [token, setToken] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const pending = useRef(false);
  const live = useRef(false);
  useEffect(() => { live.current = true; return () => { live.current = false; }; }, []);
  const { data, loading, refreshing, error: readError, refresh } = useResource(
    [executionDomain, scope, page], signal => getInventory(page, signal),
    { staleMs: 0, volatile: true, maxAgeMs: 30_000, pollMs: 10_000 },
  );
  const denied = readError instanceof ApiError && [401, 403].includes(readError.status);
  const blocked = busy || !!readError || !data;
  useEffect(() => { if (denied) setToken(''); }, [denied]);
  async function submit(path: string, body?: object) {
    if (pending.current || blocked) return;
    const generation = resourceGeneration();
    const current = () => live.current && generation === resourceGeneration();
    pending.current = true;
    setBusy(true);
    setError('');
    try {
      const response = await submitAction(path, body);
      if (!current()) return;
      if (response.token) setToken(response.token);
      if (path === '/nodes') setName('');
      setPage(1);
    } catch (e) {
      if (!current()) return;
      if (e instanceof ApiError && [401, 403].includes(e.status)) denyResource(executionDomain, e);
      else setError(e instanceof ApiError ? e.message : '提交结果未知，请刷新核对');
      void refresh();
    } finally {
      pending.current = false;
      if (current()) setBusy(false);
    }
  }
  const nodes = denied ? [] : data?.nodes ?? [];
  const names = new Map(nodes.map(n => [n.id, n.name]));
  return <Space direction="vertical" size={14} style={{ width: '100%', minWidth: 0 }}>
    {readError && <Alert type="warning" showIcon message={readError.message} action={<Button onClick={() => void refresh()}>重试</Button>} />}
    {error && <Alert type="error" showIcon message={error} />}
    {!denied && <>
      <Space wrap>
        <Input aria-label="节点名称" placeholder="节点名称" maxLength={48} value={name} onChange={e => setName(e.target.value)} />
        <Input aria-label="节点池" placeholder="节点池" maxLength={48} value={pool} onChange={e => setPool(e.target.value)} />
        <Button disabled={blocked || !label.test(name) || !label.test(pool)} icon={<Plus size={15} />}
          onClick={() => void submit('/nodes', { name, pool })}>登记节点</Button>
        <Button icon={<RefreshCw size={15} />} aria-label="刷新节点" loading={refreshing} onClick={() => void refresh()} />
        <ControlReview disabled={blocked} />
      </Space>
      {((name && !label.test(name)) || (pool && !label.test(pool))) &&
        <Typography.Text type="warning">以英文字母或数字开头，可包含下划线和短横线。</Typography.Text>}
      {token && <Alert type="info" showIcon message="节点凭据仅显示一次" description={<Space wrap>
        <Typography.Text copyable code style={{ wordBreak: 'break-all' }}>{token}</Typography.Text>
        <Button icon={<Check size={14} />} onClick={() => setToken('')}>已保存凭据</Button>
      </Space>} />}
      <Table<Agent> size="small" rowKey="id" loading={loading} dataSource={nodes} scroll={{ x: 700 }}
        pagination={{ pageSize: 5, hideOnSinglePage: true, showSizeChanger: false }} columns={[
          { title: '节点', dataIndex: 'name' }, { title: '节点池', dataIndex: 'pool' },
          { title: '状态', render: (_, n) => <Tag color={n.online ? 'green' : 'default'}>
            {!n.enabled ? '已停用' : n.online ? '在线' : n.last_seen ? '离线' : '待连接'}</Tag> },
          { title: '最后心跳', render: (_, n) => n.last_seen ? formatPlatformDateTime(n.last_seen) : '—' },
          { title: '操作', render: (_, n) => <Space>
            <Popconfirm title="旧凭据将立即失效，已领取的任务会重新排队" disabled={blocked}
              onConfirm={() => submit(`/nodes/${n.id}/rotate`)}>
              <Button disabled={blocked} size="small" icon={<KeyRound size={14} />}>{n.enabled ? '轮换' : '重新启用'}</Button>
            </Popconfirm>
            {n.enabled && <Popconfirm title="停用此节点并取消派给它的专属任务？" disabled={blocked}
              onConfirm={() => submit(`/nodes/${n.id}/disable`)}>
              <Button disabled={blocked} size="small" danger icon={<Ban size={14} />}>停用</Button>
            </Popconfirm>}
          </Space> },
        ]} />
      <ExecutionDispatch nodes={nodes} busy={blocked} submit={(path, body) => void submit(path, body)} />
      <Table<RunnerJob> size="small" rowKey="id" loading={loading} dataSource={data?.jobs} scroll={{ x: 830, y: 295 }}
        pagination={false} columns={[
          { title: '检查任务', render: (_, j) => <span title={j.id}>{kinds[j.kind]} {j.alias}</span> },
          { title: '节点池 / 节点', render: (_, j) => `${j.pool} / ${names.get(j.runner ?? j.node_id ?? '') ?? '待分配'}` },
          { title: '状态', render: (_, j) => <Tag color={j.state === 'succeeded' ? 'green' : j.state === 'failed' ? 'red' : 'default'}>{states[j.state]}</Tag> },
          { title: '领取次数', dataIndex: 'attempt' }, { title: '结果', render: (_, j) => resultText(j) },
          { title: '创建时间', render: (_, j) => formatPlatformDateTime(j.created_at) },
          { title: '操作', render: (_, j) => !j.completed_at && <Popconfirm title="确认取消此任务？" disabled={blocked}
            onConfirm={() => submit(`/jobs/${j.id}/cancel`)}>
            <Button size="small" icon={<X size={14} />} disabled={blocked}>取消</Button>
          </Popconfirm> },
        ]} />
      <Pagination simple hideOnSinglePage pageSize={20} current={page} total={data?.finished ?? 0}
        disabled={busy} onChange={setPage} />
    </>}
  </Space>;
}

export function ExecutionNodes({ scope }: { scope: string }) {
  const [open, setOpen] = useState(false);
  return <>
    <Button aria-label="执行节点" icon={<Server size={16} />} onClick={() => setOpen(true)}>执行节点</Button>
    {open && <Modal width={1060} title="执行节点" open footer={null} maskClosable={false}
      onCancel={() => setOpen(false)}><Panel key={scope} scope={scope} /></Modal>}
  </>;
}
