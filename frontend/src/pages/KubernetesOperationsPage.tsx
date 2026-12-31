import { useEffect, useRef, useState } from 'react';
import { Alert, Button, Input, Pagination, Select, Skeleton, Space, Tag, Tooltip } from 'antd';
import { ListChecks, RefreshCw, Send } from 'lucide-react';
import { ApiError } from '../api/client';
import type { KubernetesCluster } from '../api/kubernetes';
import {
  getClusterOperations, getOperationProfiles, updateClusterOperation, type OperationProfile, type OperationWrite,
} from '../api/kubernetesOperations';
import { ResourceFailure } from '../components/ResourceFailure';
import { denyResource, invalidateResources, resourceGeneration } from '../hooks/resourceStore';
import { useResource } from '../hooks/useResource';
import { usePagedResource } from '../hooks/usePagedResource';
import {
  ChangeTargetPicker, useChangeTarget, type ChangeAction, type ChangeLink, type Target,
} from './KubernetesChangesPageTarget';
import { actionName, adoptionScope, KubernetesOperationRow, type WriteOperation } from './KubernetesOperationRow';
import './kubernetesChanges.css';

const pageSize = 10;
type OrderContext = { cluster: KubernetesCluster; initialAction?: ChangeAction; onPreflight: ChangeLink };
type Notice = { type: 'warning' | 'error' | 'success'; text: string };
type OperationAction = OperationProfile['action'];

function preflightAction(action?: OperationAction): ChangeAction | undefined {
  return action === 'helm_adopt' ? 'helm' : action;
}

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
      <span className="k8s-operation-summary">{profile.summary}</span></div>
    {profile.action === 'helm_adopt' && <Alert type="info" showIcon message={adoptionScope} />}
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

function useProfiles(cluster: KubernetesCluster) {
  return useResource(['kubernetes', 'operation-profiles', cluster.id, cluster.revision],
    signal => getOperationProfiles(cluster.id, signal), { staleMs: 0, maxAgeMs: 30_000, volatile: true });
}

function PlanPicker({ items, plan, busy, select }: {
  items: OperationProfile[]; plan?: OperationProfile; busy: boolean; select: (plan: OperationProfile) => void;
}) {
  const helm = items.some(item => item.action === 'helm');
  const [open, setOpen] = useState(false);
  return <Select aria-label="变更方案" placeholder="选择变更方案" disabled={busy}
    className={`k8s-operation-select${helm ? ' k8s-helm-select' : ''}`} value={plan?.id}
    virtual={!helm} onOpenChange={setOpen} listHeight={helm ? 350 : 256} onChange={id => {
      const next = items.find(item => item.id === id);
      if (next) select(next);
    }}
    options={items.map(item => ({ value: item.id, label: item.label, profile: item }))}
    optionRender={({ data: { profile } }) => <div className="k8s-plan-option">
      <Tag>{actionName[profile.action]}</Tag><span>{profile.label}</span>
      {!profile.available && <Tag color="warning">不可申请</Tag>}
      {open && profile.action === 'helm' && <small>{profile.summary}</small>}
    </div>} />;
}

function Profiles({ cluster, initialAction, onPreflight, query, write, disabled, busy, unavailable }: OrderContext & {
  query: ReturnType<typeof useProfiles>;
  write: WriteOperation; disabled: boolean; busy: boolean; unavailable: boolean;
}) {
  const [selected, setSelected] = useState<OperationProfile>();
  const [action, setAction] = useState<OperationAction | undefined>(initialAction);
  const items = query.data?.items.filter(item => !action || item.action === action
    || (action === 'helm' && item.action === 'helm_adopt'));
  const plan = items?.find(item => item.id === selected?.id && item.action === selected.action && item.summary === selected.summary);
  useEffect(() => { if (selected && !plan) setSelected(undefined); }, [selected, plan]);
  return <section aria-label="可用变更方案">
    <Space wrap className="k8s-operation-filter">
      <Select<OperationAction> aria-label="方案类型" placeholder="全部变更类型" allowClear value={action}
        disabled={busy} onChange={value => { setSelected(undefined); setAction(value); }}
        options={(Object.keys(actionName) as OperationAction[]).map(value => ({ value, label: actionName[value] }))} />
      <Button icon={<ListChecks size={15} />} disabled={unavailable || busy}
        onClick={() => onPreflight(cluster, preflightAction(plan?.action ?? action))}>前往变更预检</Button>
    </Space>
    <ResourceFailure title="变更方案" {...query} retained={!!items} />
    {query.loading && <Skeleton active paragraph={{ rows: 1 }} title={false} />}
    {query.data?.items.length === 0 && <Alert type="info" showIcon message="当前集群尚未配置变更方案"
      description="缺少受信方案或可用执行环境，请联系平台管理员。" />}
    {action && !!query.data?.items.length && !items?.length && <Alert type="info" showIcon
      message={`${actionName[action]}没有匹配的变更方案`} />}
    {!!items?.length && <PlanPicker items={items} plan={plan} select={setSelected} busy={busy} />}
    {plan && <Application key={`${plan.action}:${plan.id}:${plan.summary}`} profile={plan} revision={cluster.revision}
      write={write} busy={busy} disabled={disabled || !!query.error || query.refreshing} />}
  </section>;
}

function ClusterOrders({ cluster, unavailable, initialAction, onPreflight }: OrderContext & { unavailable: boolean }) {
  const [expanded, setExpanded] = useState<string>();
  const profiles = useProfiles(cluster);
  const list = usePagedResource(['kubernetes', 'operations', cluster.id, cluster.revision],
    (page, signal) => getClusterOperations(cluster.id, (page - 1) * pageSize, pageSize, signal),
    { volatile: false, staleMs: 0, maxAgeMs: 30_000, pollMs: 15_000, pageStateKey: `kubernetes:orders:${cluster.id}` });
  const { busy, notice, write } = useOperationWrite(cluster.id, () => { setExpanded(undefined); list.setPage(1); });
  const blocked = unavailable || busy || !!list.error || list.loading || list.refreshing;
  return <>
    <Profiles cluster={cluster} initialAction={initialAction} onPreflight={onPreflight} unavailable={unavailable} query={profiles}
      write={write} disabled={blocked} busy={busy} />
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
        adoptionReady={item.action === 'helm_adopt' && item.cluster_revision === cluster.revision && profiles.data?.items.some(plan =>
          plan.action === 'helm_adopt' && plan.id === item.profile_id && plan.available && plan.summary === item.summary)}
        write={write} busy={busy}
        disabled={blocked || (item.action === 'helm_adopt' && ['pending', 'approved'].includes(item.status)
          && (!!profiles.error || profiles.refreshing))} />)}
      {list.data && list.data.total > pageSize && <Pagination simple current={list.page} pageSize={pageSize}
        total={list.data.total} disabled={busy} onChange={page => { setExpanded(undefined); list.setPage(page); }} />}
    </section>
  </>;
}

export function KubernetesOperationsPage({ initialCluster, initialAction, onPreflight }: {
  initialCluster?: Target; initialAction?: ChangeAction; onPreflight: ChangeLink;
}) {
  const target = useChangeTarget(initialCluster);
  const { cluster, unavailable, list } = target;
  return <section className="k8s-preflight k8s-operations">
    <div className="page-heading"><h2>集群变更工单</h2>
      <Tooltip title="刷新集群与方案"><Button aria-label="刷新集群与方案" loading={list.refreshing}
        icon={<RefreshCw size={16} />} onClick={() => invalidateResources(['kubernetes'])} /></Tooltip></div>
    <ChangeTargetPicker target={target} />
    {cluster && <ClusterOrders key={`${cluster.id}:${cluster.revision}`} cluster={cluster} unavailable={unavailable}
      initialAction={initialCluster?.id === cluster.id && initialCluster.revision === cluster.revision ? initialAction : undefined}
      onPreflight={onPreflight} />}
  </section>;
}
