import { useEffect, useRef, useState } from 'react';
import { Alert, Button, Input, Pagination, Select, Skeleton, Space, Tag, Tooltip } from 'antd';
import { ListChecks, RefreshCw, Send } from 'lucide-react';
import { ApiError } from '../api/client';
import { getKubernetesClusters, type KubernetesCluster } from '../api/kubernetes';
import {
  getClusterOperations, getOperationProfiles, updateClusterOperation, type OperationProfile, type OperationWrite,
} from '../api/kubernetesOperations';
import { ResourceFailure } from '../components/ResourceFailure';
import { denyResource, invalidateResources, resourceGeneration } from '../hooks/resourceStore';
import { usePageState, useResource } from '../hooks/useResource';
import { usePagedResource } from '../hooks/usePagedResource';
import { actionName, KubernetesOperationRow, type WriteOperation } from './KubernetesOperationRow';
import './kubernetesChanges.css';

const pageSize = 10;
const clusterPageSize = 50;
type Target = Pick<KubernetesCluster, 'id' | 'name' | 'revision'>;
type Notice = { type: 'warning' | 'error' | 'success'; text: string };

function requestId(): string {
  if (typeof crypto.randomUUID === 'function') return crypto.randomUUID();
  // Local HTTP deployments do not expose randomUUID.
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  const hex = Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('');
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-');
}

function Application({ profile, revision, write, disabled, busy }: {
  profile: OperationProfile; revision: number; write: WriteOperation; disabled: boolean; busy: boolean;
}) {
  const [draft, setDraft] = useState('');
  const token = useRef<{ reason: string; id: string }>();
  const reason = draft.trim();
  const valid = reason.length >= 5 && reason.length <= 300;
  async function submit(): Promise<void> {
    if (disabled || !valid || !profile.available) return;
    if (token.current?.reason !== reason) token.current = { reason, id: requestId() };
    const ok = await write({ kind: 'submit', body: {
      profile_id: profile.id, expected_revision: revision, reason, request_id: token.current.id,
    } });
    if (ok) { token.current = undefined; setDraft(''); }
  }
  return <div className="k8s-helm-approval-form">
    <div><Tag color={profile.available ? 'blue' : 'warning'}>{actionName[profile.action]}</Tag>
      <span>{profile.summary}</span></div>
    {!profile.available ? <Alert type="warning" showIcon message={profile.reason || '当前方案不可申请'} /> : <>
      <label>申请原因<Input.TextArea value={draft} disabled={busy} rows={2} maxLength={300}
        placeholder="请填写 5 至 300 个字符" onChange={event => setDraft(event.target.value)} /></label>
      <div><Button type="primary" icon={<Send size={15} />} disabled={disabled || !valid}
        onClick={() => void submit()}>提交申请</Button></div>
    </>}
  </div>;
}

function writeFailure(error: unknown): Notice {
  if (error instanceof ApiError && error.status < 500 && error.status !== 408) {
    const message = error.status === 409 ? '工单状态或方案已变化，请核对最新记录'
      : error.status === 422 ? '变更信息无效，请核对方案和原因' : error.message;
    return { type: 'error', text: message };
  }
  return { type: 'warning', text: '提交结果尚未确认，请先刷新工单核对状态，避免重复操作。' };
}

function useOperationWrite(id: string, onCreated: () => void) {
  const active = useRef<AbortController>();
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<Notice>();
  useEffect(() => () => active.current?.abort(), []);
  const write: WriteOperation = async (change: OperationWrite) => {
    if (active.current) return false;
    const controller = new AbortController();
    const generation = resourceGeneration();
    const current = () => !controller.signal.aborted && resourceGeneration() === generation;
    active.current = controller;
    setBusy(true);
    setNotice(undefined);
    try {
      const saved = await updateClusterOperation(id, change, controller.signal);
      if (!current()) return false;
      if (change.kind === 'submit') {
        onCreated();
        setNotice({ type: 'success', text: `申请已登记，工单编号：${saved.id}` });
      }
      return true;
    } catch (error) {
      if (!current()) return false;
      if (error instanceof ApiError && [401, 403].includes(error.status)) denyResource('kubernetes', error);
      else {
        setNotice(writeFailure(error));
        invalidateResources(['kubernetes']);
      }
      return false;
    } finally {
      active.current = undefined;
      if (current()) setBusy(false);
    }
  };
  return { busy, notice, write };
}

function Profiles({ cluster, write, disabled, busy }: {
  cluster: Target; write: WriteOperation; disabled: boolean; busy: boolean;
}) {
  const [selected, setSelected] = useState<string>();
  const query = useResource(['kubernetes', 'operation-profiles', cluster.id, cluster.revision],
    signal => getOperationProfiles(cluster.id, signal), { staleMs: 5000, maxAgeMs: 30_000, cancelOnUnmount: true });
  const items = query.data?.items;
  const plan = items?.find(item => item.id === selected);
  return <section aria-label="可用变更方案">
    <ResourceFailure title="变更方案" {...query} retained={!!items} />
    {query.loading && <Skeleton active paragraph={{ rows: 1 }} title={false} />}
    {items?.length === 0 && <Alert type="info" showIcon message="当前集群尚未配置变更方案"
      description="缺少受信方案或可用执行环境，请联系平台管理员。" />}
    {!!items?.length && <Select aria-label="变更方案" placeholder="选择变更方案" disabled={busy}
      className="k8s-operation-select" value={plan?.id} onChange={setSelected}
      options={items.map(item => ({ value: item.id, label: item.label, action: item.action }))}
      optionRender={option => <><Tag>{actionName[option.data.action]}</Tag>{option.label}</>} />}
    {plan && <Application key={`${plan.id}:${plan.summary}`} profile={plan} revision={cluster.revision}
      write={write} busy={busy} disabled={disabled || !!query.error || query.refreshing} />}
  </section>;
}

function ClusterOrders({ cluster, unavailable }: { cluster: Target; unavailable: boolean }) {
  const [expanded, setExpanded] = useState<string>();
  const list = usePagedResource(['kubernetes', 'operations', cluster.id, cluster.revision],
    (page, signal) => getClusterOperations(cluster.id, (page - 1) * pageSize, pageSize, signal),
    { volatile: false, staleMs: 0, maxAgeMs: 30_000, pollMs: 15_000, pageStateKey: `kubernetes:orders:${cluster.id}` });
  const { busy, notice, write } = useOperationWrite(cluster.id, () => { setExpanded(undefined); list.setPage(1); });
  const blocked = unavailable || busy || !!list.error || list.loading || list.refreshing;
  return <>
    <Profiles cluster={cluster} write={write} disabled={blocked} busy={busy} />
    {notice && <Alert showIcon type={notice.type} message={notice.text} />}
    <section className="k8s-helm-approvals" aria-label="变更记录">
      <div className="k8s-helm-approval-heading"><h3>变更记录</h3>
        <Tooltip title="刷新工单"><Button aria-label="刷新工单" loading={list.refreshing} disabled={busy || list.loading}
          size="small" icon={<RefreshCw size={15} />} onClick={() => void list.refresh()} /></Tooltip>
      </div>
      <ResourceFailure title="变更记录" {...list} retained={!!list.data} />
      {list.loading && <Skeleton active paragraph={{ rows: 3 }} title={false} />}
      {list.data?.total === 0 && <span>暂无变更记录</span>}
      {!!list.data?.items.length && <div className="k8s-operation-head">
        <span /><span>变更与方案</span><span>申请人</span><span>申请时间</span><span>状态</span>
      </div>}
      {list.data?.items.map(item => <KubernetesOperationRow key={item.id} item={item} cluster={cluster.name}
        open={expanded === item.id} toggle={() => setExpanded(expanded === item.id ? undefined : item.id)}
        write={write} busy={busy} disabled={blocked} />)}
      {list.data && list.data.total > pageSize && <Pagination simple current={list.page} pageSize={pageSize}
        total={list.data.total} disabled={busy} onChange={page => { setExpanded(undefined); list.setPage(page); }} />}
    </section>
  </>;
}

export function KubernetesOperationsPage({ initialCluster, onPreflight }: {
  initialCluster?: Target; onPreflight: (cluster: KubernetesCluster) => void;
}) {
  const [selected, setSelected] = usePageState<string | undefined>('kubernetes:operation-target', initialCluster?.id);
  const clusters = usePagedResource(['kubernetes', 'operation-targets', 'active'],
    (page, signal) => getKubernetesClusters({ status: 'active', offset: (page - 1) * clusterPageSize,
      limit: clusterPageSize }, signal),
    { volatile: false, staleMs: 15_000, maxAgeMs: 60_000, pageStateKey: 'kubernetes:target-page' });
  const cluster = clusters.data?.items.find(item => item.id === selected && item.lifecycle === 'active');
  const unavailable = clusters.loading || clusters.refreshing || !!clusters.error;
  return <section className="k8s-preflight k8s-operations">
    <div className="page-heading"><h2>集群变更工单</h2>
      <Tooltip title="刷新集群与方案"><Button aria-label="刷新集群与方案" loading={clusters.refreshing}
        icon={<RefreshCw size={16} />} onClick={() => invalidateResources(['kubernetes'])} /></Tooltip></div>
    <ResourceFailure title="目标集群" {...clusters} retained={!!clusters.data} />
    <Space wrap>
      <Select aria-label="目标集群" className="k8s-operation-select" showSearch optionFilterProp="label"
        placeholder="选择目标集群" loading={clusters.loading} value={cluster?.id} onChange={setSelected}
        options={clusters.data?.items.map(item => ({ value: item.id, label: item.name })) ?? []} />
      {clusters.data && clusters.data.total > clusterPageSize && <Pagination simple current={clusters.page}
        pageSize={clusterPageSize} total={clusters.data.total} onChange={clusters.setPage} />}
      {cluster && <Button icon={<ListChecks size={15} />} onClick={() => onPreflight(cluster)}>前往变更预检</Button>}
    </Space>
    {clusters.data?.total === 0 && <Alert type="info" showIcon message="暂无启用的集群，请先在集群接入中登记。" />}
    {cluster && <ClusterOrders key={`${cluster.id}:${cluster.revision}`} cluster={cluster} unavailable={unavailable} />}
  </section>;
}
