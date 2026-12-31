import { useState } from 'react';
import { Button, Input, Modal, Space, Tag } from 'antd';
import { Check, ChevronDown, ChevronUp, Play, RefreshCw, X } from 'lucide-react';
import type { ClusterOperation, OperationWrite } from '../api/kubernetesOperations';
import { formatPlatformDateTime as dateTime } from '../utils/platformPreferences';

export const actionName: Record<ClusterOperation['action'], string> = {
  scale: '节点扩容', upgrade: '版本升级', backup: '集群备份', restore: '集群恢复', helm: 'Helm 应用',
};
const statusName: Record<ClusterOperation['status'], [string, string]> = {
  pending: ['待审批', 'warning'], approved: ['已批准 · 未执行', 'blue'], rejected: ['已拒绝', 'error'],
  running: ['执行中', 'processing'], succeeded: ['已成功', 'success'], failed: ['执行失败', 'error'],
  unknown: ['结果待核对', 'warning'], expired: ['已过期', 'default'],
};

export type WriteOperation = (change: OperationWrite) => Promise<boolean>;
interface ActionProps {
  item: ClusterOperation;
  cluster: string;
  write: WriteOperation;
  disabled: boolean;
  busy: boolean;
}

function OperationActions({ item, cluster, write, disabled, busy }: ActionProps) {
  const [opinion, setOpinion] = useState('');
  const [confirm, setConfirm] = useState(false);
  const reason = opinion.trim();
  const valid = reason.length >= 5 && reason.length <= 300;
  const review = (decision: 'approve' | 'reject') => {
    if (!disabled && valid) void write({ kind: 'review', id: item.id, body: { reason, decision } });
  };
  if (item.can_review && item.status === 'pending') return <div className="k8s-helm-approval-form">
    <label>审核意见<Input.TextArea rows={2} maxLength={300} value={opinion} disabled={busy}
      placeholder="请填写 5 至 300 个字符" onChange={event => setOpinion(event.target.value)} /></label>
    <Space>
      <Button type="primary" icon={<Check size={15} />} disabled={!valid || disabled}
        onClick={() => review('approve')}>批准申请</Button>
      <Button danger icon={<X size={15} />} disabled={!valid || disabled}
        onClick={() => review('reject')}>拒绝申请</Button>
    </Space>
  </div>;
  if (item.can_execute && item.status === 'approved') return <>
    <Button type="primary" icon={<Play size={15} />} disabled={disabled} onClick={() => setConfirm(true)}>执行变更</Button>
    <Modal open={confirm} title={`确认执行${actionName[item.action]}变更`} okText="确认执行" cancelText="返回"
      width={640}
      okButtonProps={{ disabled, danger: true }} confirmLoading={busy} onCancel={() => setConfirm(false)}
      onOk={() => { if (!disabled) { setConfirm(false); void write({ kind: 'execute', id: item.id }); } }}>
      <p>目标集群：{cluster}（修订 {item.cluster_revision}）</p>
      <p>工单编号：{item.id}</p>
      <p className="k8s-operation-summary">{item.label} · {item.summary}</p>
    </Modal>
  </>;
  return item.can_reconcile && ['running', 'unknown'].includes(item.status)
    ? <Button icon={<RefreshCw size={15} />} disabled={disabled}
      onClick={() => void write({ kind: 'reconcile', id: item.id })}>核对状态</Button> : null;
}

function Details(props: ActionProps) {
  const { item } = props;
  return <div className="k8s-helm-approval-detail">
    <dl>
      <div><dt>工单编号</dt><dd>{item.id}</dd></div>
      <div><dt>集群修订</dt><dd>{item.cluster_revision}</dd></div>
      <div><dt>审核人</dt><dd>{item.reviewed_by ?? '—'}</dd></div>
      <div><dt>申请有效至</dt><dd>{dateTime(item.expires_at)}</dd></div>
      <div><dt>最近更新</dt><dd>{dateTime(item.updated_at)}</dd></div>
      <div className="k8s-helm-wide"><dt>审计编号</dt><dd>{item.trace_id}</dd></div>
      <div className="k8s-helm-wide"><dt>变更范围</dt><dd className="k8s-operation-summary">{item.summary}</dd></div>
      <div className="k8s-helm-wide"><dt>申请原因</dt><dd>{item.reason}</dd></div>
      {item.review_reason && <div className="k8s-helm-wide"><dt>审核意见</dt><dd>{item.review_reason}</dd></div>}
      {item.result && <div className="k8s-helm-wide"><dt>执行结果</dt><dd className="k8s-operation-summary">{item.result}</dd></div>}
    </dl>
    <OperationActions key={`${item.status}:${item.updated_at}`} {...props} />
  </div>;
}

export function KubernetesOperationRow(props: ActionProps & { open: boolean; toggle: () => void }) {
  const { item, open, toggle } = props;
  const [status, color] = statusName[item.status];
  return <div className="k8s-helm-approval-row">
    <Button type="text" aria-label={`查看工单：${item.id}`} aria-expanded={open}
      className="k8s-helm-approval-toggle k8s-operation-toggle" onClick={toggle}>
      {open ? <ChevronUp size={16} /> : <ChevronDown size={16} />}
      <span>{actionName[item.action]} · {item.label}</span>
      <span>{item.requested_by}</span>
      <time dateTime={item.created_at}>{dateTime(item.created_at)}</time>
      <Tag color={color}>{status}</Tag>
    </Button>
    {open && <Details {...props} />}
  </div>;
}
