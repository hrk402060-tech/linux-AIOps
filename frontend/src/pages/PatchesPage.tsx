import { useEffect, useId, useRef, useState } from 'react';
import { Alert, Button, Empty, Input, Modal, Skeleton, Space, Table, Tag, message } from 'antd';
import { Download, RefreshCw, ShieldCheck, Undo2 } from 'lucide-react';
import { approvePatchAdvice, executePatchAdvice, getPatchAdviceForView, rollbackPatchAdvice, type PatchAdvice } from '../api/patches';
import { vulnerabilitySeverityColors, vulnerabilitySeverityLabels, type VulnerabilitySeverity } from '../types/vulnerability';
import { ResourceFailure } from '../components/ResourceFailure';
import { usePageState, useResource, useViewVisible } from '../hooks/useResource';
import { resourceGeneration } from '../hooks/resourceStore';
import { usePatchBatch, type BatchAuthority } from './PatchBatch';
import { PatchFleet } from './PatchFleet';

const approvalPhrase = '确认补丁建议';
const executionPhrase = '确认更新软件包';
const defaultReason = '已完成变更，等待重新扫描验证';
type PatchAction = 'approve' | 'execute' | 'rollback';
type AdviceRow = Pick<PatchAdvice, 'id' | 'asset_id' | 'asset_name' | 'cve_id' | 'package_name' | 'current_version'
  | 'target_version' | 'status' | 'target_version_relation' | 'target_version_issue' | 'severity' | 'source_name'
  | 'rollback_plan' | 'history_count' | 'execution_enabled' | 'execution_issue' | 'rollback_enabled'
  | 'package_manager' | 'package_arch' | 'verified_version' | 'change_status' | 'batch_packages'>;
type SelectedAdvice = { item: AdviceRow; action: PatchAction; phrase: string };
type Authority = BatchAuthority & { approval: string; receipt?: string };
const patchStatusLabels: Record<PatchAdvice['status'], string> = {
  pending_approval: '待人工确认', pending_verification: '待复扫验证',
  fixed: '已修复', ignored: '已忽略', risk_accepted: '风险接受',
  invalid_target: '目标版本异常', manual_confirmation: '需人工核对',
};

function canApproveAdvice(item: AdviceRow): boolean {
  return item.status === 'pending_approval' && item.target_version_relation === 'higher_than_current'
    && !item.target_version_issue;
}

function displayedStatus(item: AdviceRow): PatchAdvice['status'] {
  if (item.status !== 'pending_approval' || canApproveAdvice(item)) return item.status;
  return ['lower_than_current', 'equal_to_current'].includes(item.target_version_relation ?? '')
    ? 'invalid_target' : 'manual_confirmation';
}

function versionIssue(item: AdviceRow): string | null {
  if (item.target_version_issue) return item.target_version_issue;
  if (!['pending_approval', 'manual_confirmation', 'invalid_target'].includes(item.status)) return null;
  if (item.target_version_relation === 'lower_than_current') return '目标版本低于当前版本，禁止确认降级建议';
  if (item.target_version_relation === 'equal_to_current') return '目标版本与当前版本相同，不能作为升级建议';
  if (item.status === 'manual_confirmation') return '厂商修复证据不足，请人工核对漏洞判定';
  return item.target_version_relation === 'higher_than_current' ? null : '版本比较证据不足，请人工核对厂商公告';
}

function visibleAdvice(item: PatchAdvice): AdviceRow {
  const { id, asset_id, asset_name, cve_id, package_name, current_version, target_version, status,
    target_version_relation, target_version_issue, severity, source_name, rollback_plan, history_count,
    execution_enabled, execution_issue, package_manager, package_arch, verified_version, change_status, rollback_enabled } = item;
  return { id, asset_id, asset_name, cve_id, package_name, current_version, target_version, status,
    target_version_relation, target_version_issue, severity, source_name, rollback_plan, history_count,
    execution_enabled, execution_issue, package_manager, package_arch, verified_version, change_status, rollback_enabled,
    batch_packages: item.batch_packages };
}

function canRollback(item: AdviceRow, receipt?: string): boolean {
  return Boolean(item.rollback_enabled && item.status === 'pending_verification' && item.verified_version
    && item.package_arch && item.package_manager && receipt && /^[0-9a-f]{32}$/.test(receipt));
}

function usePatchList() {
  // Approval material belongs to the active view and must not follow the list into the cache.
  const approvals = useRef(new Map<string, Authority>());
  const visible = useViewVisible();
  const resource = useResource(['patches'], async signal => {
    const rows = await getPatchAdviceForView(signal);
    signal.throwIfAborted();
    approvals.current = new Map(rows.map(row => [row.id, { approval: row.approval_phrase, receipt: row.rollback_id,
      batch_finding_ids: row.batch_finding_ids, batch_rollback_id: row.batch_rollback_id, batch_rollback_ids: row.batch_rollback_ids }]));
    return rows.map(visibleAdvice);
  }, { staleMs: 0, maxAgeMs: 60_000, pollMs: 30_000, cancelOnUnmount: true });
  useEffect(() => {
    if (resource.error || !visible || !resource.data) approvals.current.clear();
    // A remount can share an outstanding list request, but never its old view's action material.
    else if (resource.data?.length && !resource.refreshing && !approvals.current.size) void resource.refresh();
  }, [resource.data, resource.error, resource.refreshing, resource.refresh, visible]);
  return { ...resource, approvals: approvals.current, visible };
}

export function PatchesPage({ canFleet = false }: { canFleet?: boolean }) {
  const { data: items, loading, refreshing, error, updatedAt, refresh, approvals, visible } = usePatchList();
  const [page, setPage] = usePageState('patches:page', 1);
  const [selection, setSelection] = useState<SelectedAdvice | null>(null);
  const [reason, setReason] = useState(defaultReason);
  const [confirmation, setConfirmation] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const pending = useRef(false), fieldId = useId();
  const target = selection?.item;
  const executing = selection?.action === 'execute';
  const rollingBack = selection?.action === 'rollback';
  const phrase = rollingBack ? '确认回退软件包' : executing ? executionPhrase : approvalPhrase;
  const reasonLabel = rollingBack ? '回退原因' : executing ? '更新原因' : '审批原因';
  const reasonLength = reason.trim().length;
  const reasonError = reason.length === 0 ? '' : reasonLength < 2 ? `${reasonLabel}不足 2 个字符，请补充说明。`
    : reasonLength > 1000 ? `${reasonLabel}不能超过 1000 个字符。` : '';
  const confirmationError = confirmation.length > 0 && confirmation.trim() !== phrase
    ? `确认文本不匹配，请输入“${phrase}”。` : '';
  const current = target && items?.find(item => item.id === target.id);
  const authority = target && approvals.get(target.id);
  const changed = !!target && (current !== target || (rollingBack ? authority?.receipt : authority?.approval) !== selection?.phrase);
  const batch = usePatchBatch({ items, approvals, active: visible && !!items && !error,
    disabled: refreshing || submitting || !!selection, refresh });
  const stale = !visible || !!error || refreshing || batch.busy;
  const valid = Boolean(target && !stale && !changed && (rollingBack ? canRollback(target, selection?.phrase) : executing ? target.execution_enabled :
    canApproveAdvice(target) && selection?.phrase === `APPROVE ${target.id}`)
    && reasonLength >= 2 && reasonLength <= 1000 && confirmation.trim() === phrase);
  const [messages, holder] = message.useMessage();
  useEffect(() => {
    if (!visible || !items) { setSelection(null); setConfirmation(''); setReason(''); }
  }, [visible, items]);
  const openAction = (item: AdviceRow, action: PatchAction) => {
    const auth = approvals.get(item.id);
    if (stale || !auth || pending.current || !(action === 'rollback' ? canRollback(item, auth.receipt)
      : action === 'execute' ? item.execution_enabled : canApproveAdvice(item))) return;
    setSelection({ item, action, phrase: action === 'rollback' ? auth.receipt ?? '' : auth.approval });
    setReason(action === 'approve' ? defaultReason : ''); setConfirmation('');
  };
  const submit = async () => {
    if (!selection || !target || !valid || pending.current) return;
    const scope = resourceGeneration();
    pending.current = true; setSubmitting(true);
    try {
      if (rollingBack) {
        await rollbackPatchAdvice(target.id, reason.trim(), confirmation.trim(), selection.phrase);
      } else if (executing) {
        await executePatchAdvice(target.id, reason.trim(), confirmation.trim());
      } else {
        await approvePatchAdvice(target.id, reason.trim(), selection.phrase);
      }
      if (scope !== resourceGeneration()) return;
      messages.success(rollingBack ? '已回退并核实原版本，请检查服务后复扫'
        : executing ? '软件包已更新，等待重新扫描验证' : '已人工确认，等待重新扫描验证');
      setSelection(null);
    } catch (error) {
      if (scope !== resourceGeneration()) return;
      messages.error(error instanceof Error ? error.message : executing ? '补丁更新失败' : '审批失败');
      if (executing || rollingBack) { setSelection(null); void refresh(); }
    } finally { pending.current = false; setSubmitting(false); }
  };
  return <section className="scan-tasks-page">{holder}
    <div className="page-heading"><div><h1>补丁与变更中心</h1><p className="page-subtitle">查看补丁建议与人工确认状态，跟踪修复验证。</p></div>
      <Space wrap>{canFleet && visible && items && !error && <PatchFleet rows={items} approvals={approvals}
        disabled={!!selection || stale || submitting} />}
        <Button aria-label="刷新补丁建议" icon={<RefreshCw size={17} />}
          loading={loading || refreshing} onClick={() => void refresh()} /></Space></div>
    <div className="metric-band">
      <div><span>待人工确认</span><strong>{items?.filter(canApproveAdvice).length ?? '—'}</strong></div>
      <div><span>待确认高危</span><strong>{items?.filter(item => canApproveAdvice(item) && ['critical', 'high'].includes(item.severity)).length ?? '—'}</strong></div>
      <div><span>支持自动更新</span><strong>{items?.filter(item => item.execution_enabled).length ?? '—'}</strong></div>
      <div><span>验证方式</span><strong>重新扫描</strong></div>
    </div>
    <ResourceFailure title="补丁建议" error={error} retained={!!items} updatedAt={updatedAt} refresh={refresh} />
    {batch.controls}
    <div className="table-frame"><Table<AdviceRow> rowKey="id" dataSource={items} scroll={{ x: 1480 }}
      pagination={{ current: page, onChange: setPage, pageSize: 10, showSizeChanger: false }}
      locale={{ emptyText: loading ? <Skeleton active /> : items ? <Empty description="暂无补丁建议" /> : null }} columns={[
      { title: '资产 / CVE', render: (_, item) => <Space>{batch.checkbox(item)}<div className="asset-identity"><span><ShieldCheck size={17} /></span><div><strong>{item.asset_name}</strong><small>{item.asset_id} · {item.cve_id}</small></div></div></Space> },
      { title: '软件包', render: (_, item) => <div className="stacked-cell">
        {item.batch_packages?.length ? item.batch_packages.map(row => <strong key={row.name}>{row.name}</strong>) : <strong>{item.package_name}</strong>}
        <small>{[item.package_manager?.toUpperCase(), item.package_arch].filter(Boolean).join(' · ')}</small></div> },
      { title: '扫描时版本', render: (_, item) => <div className="stacked-cell">
        {item.batch_packages?.length ? item.batch_packages.map(row => <span key={row.name}>{row.before}
          {row.observed ? <small>回读：{row.observed} · {row.arch}</small> : null}</span>) : item.current_version}
        {item.verified_version && !item.batch_packages ? <small>{item.change_status === 'patch_rolled_back' ? '回退核实' : '更新核实'}：{item.verified_version}</small> : null}
        {item.change_status?.endsWith('uncertain') ? <small className="danger-text">变更未核实，请检查事务并复扫</small> : null}</div> },
      { title: '目标版本', render: (_, item) => <div className="stacked-cell">{item.batch_packages?.length
        ? item.batch_packages.map(row => <strong key={row.name}>{row.after}</strong>)
        : <><strong>{item.target_version}</strong>{versionIssue(item) ? <small className="danger-text">{versionIssue(item)}</small> : null}</>}</div> },
      { title: '回滚预案', dataIndex: 'rollback_plan', width: 300, render: (value: string) => <span className="stacked-cell">{value}</span> },
      { title: '级别', dataIndex: 'severity', render: (value: string) => <Tag color={vulnerabilitySeverityColors[value as VulnerabilitySeverity] ?? 'default'}>{vulnerabilitySeverityLabels[value as VulnerabilitySeverity] ?? '未知'}</Tag> },
      { title: '来源', dataIndex: 'source_name' },
      { title: '历史扫描', dataIndex: 'history_count', render: (value: number) => `${value} 次` },
      { title: '状态', render: (_, item) => <Tag color={displayedStatus(item) === 'invalid_target' ? 'red' : item.status === 'pending_verification' ? 'blue' : item.status === 'fixed' ? 'green' : 'gold'}>{patchStatusLabels[displayedStatus(item)]}</Tag> },
      { title: '操作', width: 216, render: (_, item) => <Space wrap size={6}>
        {item.execution_enabled ? <Button size="small" type="primary" icon={<Download size={14} />} disabled={submitting || stale || !approvals.has(item.id)} onClick={() => openAction(item, 'execute')}>自动更新</Button> : null}
        {batch.rollback(item) ?? (canRollback(item, approvals.get(item.id)?.receipt) ? <Button size="small" danger icon={<Undo2 size={14} />} disabled={submitting || stale}
          onClick={() => openAction(item, 'rollback')}>回退版本</Button>
          : <Button size="small" disabled={!canApproveAdvice(item) || submitting || stale || !approvals.has(item.id)} onClick={() => openAction(item, 'approve')}>确认建议</Button>)}
        {!item.execution_enabled && item.execution_issue ? <small>{item.execution_issue}</small> : null}
      </Space> },
    ]} /></div>
    <Modal title={rollingBack ? '回退软件包' : executing ? '自动更新软件包' : '人工确认补丁建议'} open={selection !== null}
      onCancel={() => { if (!pending.current) setSelection(null); }} onOk={() => void submit()}
      okText={rollingBack ? '确认并回退' : executing ? '确认并更新' : '确认并等待验证'} cancelText="取消" confirmLoading={submitting}
      okButtonProps={{ disabled: submitting || !valid, danger: executing || rollingBack }}
      cancelButtonProps={{ disabled: submitting }} closable={!submitting} maskClosable={!submitting} keyboard={!submitting} destroyOnHidden>
      {target ? <>
        <p>确认对象：<strong>{target.asset_name}</strong> · <span>{target.cve_id}</span> · <span>{target.package_name}</span></p>
        <p>版本：{rollingBack ? target.verified_version : target.current_version} → {rollingBack ? target.current_version : target.target_version}</p>
        {target.package_manager ? <p>{[target.package_manager.toUpperCase(), target.package_arch].filter(Boolean).join(' · ')}</p> : null}
        {rollingBack ? <Alert type="warning" showIcon message="回退可能重新引入风险。完成后请检查服务并重新扫描。" /> : null}
        {!executing && !rollingBack && target.target_version_issue ? <Alert type="error" showIcon message="补丁建议已阻断" description={target.target_version_issue} /> : null}
        <p className="confirmation-prompt">请输入确认文本：<strong>{phrase}</strong></p>
        <Input aria-label="确认文本" value={confirmation} disabled={submitting} autoComplete="off"
          status={confirmationError ? 'error' : undefined} aria-invalid={Boolean(confirmationError)}
          aria-describedby={confirmationError ? fieldId + '-confirmation-error' : undefined}
          onChange={(event) => setConfirmation(event.target.value)} placeholder={`请输入“${phrase}”`} />
        {confirmationError ? <p id={fieldId + '-confirmation-error'} role="alert">{confirmationError}</p> : null}
        <Input.TextArea aria-label={reasonLabel} value={reason} disabled={submitting} maxLength={1000}
          status={reasonError ? 'error' : undefined} aria-invalid={Boolean(reasonError)}
          aria-describedby={`${fieldId}-reason-hint${reasonError ? ` ${fieldId}-reason-error` : ''}`}
          onChange={(event) => setReason(event.target.value)} rows={2} style={{ marginTop: 12 }} />
        <p id={fieldId + '-reason-hint'}>{reasonLabel}需 2 至 1000 个字符，首尾空格不计入。</p>
        {reasonError ? <p id={fieldId + '-reason-error'} role="alert">{reasonError}</p> : null}
        {changed || (!executing && !rollingBack && selection?.phrase !== `APPROVE ${target.id}`) ? <p role="alert">确认信息无效，请关闭后刷新补丁建议。</p> : null}
      </> : null}
    </Modal>
  </section>;
}
