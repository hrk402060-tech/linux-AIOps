import { useState } from 'react';
import { Alert, Button, Input, Pagination, Skeleton, Space, Tag } from 'antd';
import { Check, ChevronDown, ChevronUp, Play, RefreshCw, X } from 'lucide-react';
import { getHelmOrders, type HelmMode, type HelmOrder, type HelmPlan } from '../api/kubernetesHelmNative';
import { ResourceFailure } from '../components/ResourceFailure';
import { usePagedResource } from '../hooks/usePagedResource';
import { formatPlatformDateTime } from '../utils/platformPreferences';
import type { Send } from './useHelmWrite';

export const actionLabel: Record<HelmMode, string> = {
  install: '安装', upgrade: '升级', rollback: '回退', uninstall: '卸载',
};
const statuses: Record<string, string> = {
  pending: '待审批', approved: '已批准', rejected: '已拒绝', running: '执行中',
  succeeded: '已核验', unknown: '待核对', expired: '已过期', failed: '失败',
};

export function PlanSummary({ plan }: { plan: HelmPlan }) {
  return <div className="k8s-helm-resources k8s-operation-summary">
    <strong>{actionLabel[plan.mode]} · {plan.namespace}/{plan.release} · {plan.chart} {plan.version}</strong>
    {plan.current_revision > 0 && <div>当前版本 {plan.current_version} · 修订 {plan.current_revision}
      {plan.revision ? ` → 目标修订 ${plan.revision}` : ''}</div>}
    <ul className="k8s-helm-resource-list">{plan.resources.map(resource =>
      <li key={`${resource.kind}:${resource.name}`}><Tag>{resource.kind}</Tag><span>{resource.name}</span>
        <small>{resource.api_version}</small></li>)}</ul>
    <details><summary>核对摘要</summary><div>Chart：{plan.chart_digest}</div>
      <div>清单：{plan.manifest_digest}</div><div>Values：{plan.values_digest}</div></details>
  </div>;
}

type Controls = { disabled: boolean; send: Send };

function Review({ item, send, disabled }: Controls & { item: HelmOrder }) {
  const [input, setInput] = useState('');
  const base = `/requests/${item.id}`;
  const reason = input.trim();
  const target = `${item.plan.namespace}/${item.plan.release}`;
  const uninstall = item.plan.mode === 'uninstall';
  if (item.can_reconcile) return <Button disabled={disabled} icon={<RefreshCw size={15} />}
    onClick={() => void send(`${base}/reconcile`, {})}>核对 Helm 状态</Button>;
  if (item.can_review) return <div className="k8s-helm-approval-form">
    <label>审核意见<Input value={input} disabled={disabled} onChange={e => setInput(e.target.value)} maxLength={300} /></label>
    <Space><Button type="primary" icon={<Check size={15} />} disabled={disabled || reason.length < 5}
      onClick={() => void send(`${base}/review`, { decision: 'approve', reason })}>批准申请</Button>
      <Button icon={<X size={15} />} disabled={disabled || reason.length < 5}
        onClick={() => void send(`${base}/review`, { decision: 'reject', reason })}>拒绝申请</Button></Space>
  </div>;
  if (!item.can_execute) return null;
  return <div className="k8s-helm-approval-form">
    {uninstall && <Alert type="warning" message="卸载会删除本次发布管理的资源和 Helm 历史，无法通过 Helm 回退。" />}
    <label>输入 {target} 确认{actionLabel[item.plan.mode]}<Input value={input} disabled={disabled}
      onChange={e => setInput(e.target.value)} autoComplete="off" /></label>
    <div><Button type="primary" danger={uninstall} icon={<Play size={15} />} disabled={disabled || input !== target}
      onClick={() => { setInput(''); void send(`${base}/execute`, { confirmation: input }); }}>
      确认{actionLabel[item.plan.mode]}</Button></div>
  </div>;
}

function Order({ item, ...controls }: Controls & { item: HelmOrder }) {
  const [expanded, setExpanded] = useState(false);
  const plan = item.plan;
  return <div className="k8s-helm-approval-row">
    <Button className="k8s-helm-approval-toggle k8s-operation-toggle" type="text" aria-expanded={expanded}
      onClick={() => setExpanded(!expanded)}>
      {expanded ? <ChevronUp size={16} /> : <ChevronDown size={16} />}
      <span>{actionLabel[plan.mode]} · {plan.namespace}/{plan.release}</span>
      <span>{item.requested_by}</span><time>{formatPlatformDateTime(item.created_at)}</time>
      <Tag color={item.status === 'succeeded' ? 'success' : 'default'}>{statuses[item.status]}</Tag>
    </Button>
    {expanded && <div className="k8s-helm-approval-detail">
      <dl><div><dt>工单</dt><dd>{item.id}</dd></div><div><dt>审批有效至</dt><dd>{formatPlatformDateTime(item.expires_at)}</dd></div>
        <div><dt>申请原因</dt><dd>{item.reason}</dd></div>
        {item.reviewed_by && <div><dt>审核人 · {item.reviewed_by}</dt><dd>{item.review_reason}</dd></div>}</dl>
      <PlanSummary plan={plan} />
      {item.result && <p>{item.result}</p>}
      <Review key={item.status} item={item} {...controls} />
    </div>}
  </div>;
}

export function HelmNativeOrders({ id, send, disabled }: Controls & { id: string }) {
  const orders = usePagedResource(['kubernetes', 'native-orders', id],
    (page, signal) => getHelmOrders(id, (page - 1) * 10, 10, signal),
    { staleMs: 0, maxAgeMs: 30_000, volatile: true, pageStateKey: `kubernetes:native-orders:${id}` });
  return <section className="k8s-helm-approvals" aria-label="Helm 工单">
    <div className="k8s-helm-approval-heading"><h3>Helm 工单</h3><Button aria-label="刷新 Helm 工单"
      icon={<RefreshCw size={15} />} size="small" loading={orders.refreshing}
      disabled={disabled || orders.loading} onClick={() => void orders.refresh()} /></div>
    <ResourceFailure title="Helm 工单" {...orders} retained={!!orders.data} />
    {orders.loading && <Skeleton active paragraph={{ rows: 1 }} title={false} />}
    {orders.data?.total === 0 && <span>暂无 Helm 工单</span>}
    {orders.data?.items.map(item => <Order key={item.id} item={item} send={send}
      disabled={disabled || orders.refreshing || !!orders.error} />)}
    {orders.data && orders.data.total > 10 && <Pagination simple current={orders.page} pageSize={10} disabled={disabled}
      onChange={orders.setPage} total={orders.data.total} />}
  </section>;
}
