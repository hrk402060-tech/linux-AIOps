import { useEffect, useRef, useState } from 'react';
import { Alert, Button, Checkbox, Input, Modal, Space, Table, message } from 'antd';
import { ListChecks, Undo2 } from 'lucide-react';
import { executeBatch, preflightBatch, type BatchPlan, type BatchTarget, type PatchAdvice } from '../api/patches';
import { resourceGeneration } from '../hooks/resourceStore';

export type BatchAuthority = Pick<PatchAdvice, 'batch_finding_ids' | 'batch_rollback_id' | 'batch_rollback_ids'>;
type Row = Pick<PatchAdvice, 'id' | 'asset_id' | 'asset_name' | 'package_name' | 'current_version'
  | 'target_version' | 'batch_packages' | 'status'>;
type Draft = { target: BatchTarget; asset: string; snapshot: string; plan: BatchPlan };
type Props = {
  items?: Row[]; approvals: Map<string, BatchAuthority>; active: boolean; disabled: boolean;
  refresh: () => Promise<unknown> | void;
};
const token = /^[a-f0-9]{32}$/;

function snapshot(items: Row[], approvals: Map<string, BatchAuthority>, target: BatchTarget) {
  const ids = new Set(target.finding_ids);
  return JSON.stringify(items.flatMap(item => {
    const authority = approvals.get(item.id);
    const members = target.rollback_id ? authority?.batch_rollback_ids : authority?.batch_finding_ids;
    return members?.some(key => ids.has(key)) ? [[item.id, item.asset_id, item.package_name, item.current_version,
      item.target_version, item.batch_packages, item.status, members, authority?.batch_rollback_id]] : [];
  }).sort(([a], [b]) => String(a).localeCompare(String(b))));
}

export function usePatchBatch({ items = [], approvals, active, disabled, refresh }: Props) {
  const [keys, setKeys] = useState<string[]>([]);
  const [draft, setDraft] = useState<Draft>();
  const [busy, setBusy] = useState<'preflight' | 'execute'>();
  const [messages, holder] = message.useMessage();
  const inFlight = useRef<AbortController>();
  const selected = items.filter(item => keys.includes(item.id));
  const ids = selected.flatMap(item => approvals.get(item.id)?.batch_finding_ids ?? []);
  const names = selected.flatMap(item => item.batch_packages?.map(row => row.name) ?? [item.package_name]);
  const duplicate = new Set(names).size !== names.length;
  const locked = disabled || !!busy || !active || !!draft;
  const eligible = items.some(item => approvals.get(item.id)?.batch_finding_ids?.length);
  const changed = !!draft && draft.snapshot !== snapshot(items, approvals, draft.target);
  useEffect(() => {
    if (!active) { setKeys([]); setDraft(undefined); setBusy(undefined); }
    return () => { inFlight.current?.abort(); inFlight.current = undefined; };
  }, [active]);
  useEffect(() => {
    if (!disabled && active) setKeys(old => old.filter(id => approvals.get(id)?.batch_finding_ids?.length));
  }, [approvals, active, disabled]);

  const start = async (target: BatchTarget, asset: string, approval?: { reason: string; confirmation: string }) => {
    if (disabled || inFlight.current || !active || (approval && (!draft || changed))) return;
    const generation = resourceGeneration();
    const controller = new AbortController();
    const current = () => generation === resourceGeneration() && !controller.signal.aborted;
    inFlight.current = controller;
    setBusy(approval ? 'execute' : 'preflight');
    try {
      if (approval && draft) {
        await executeBatch(target, { ...approval, plan_id: draft.plan.plan_id });
        if (current()) {
          setDraft(undefined); setKeys([]);
          messages.success(target.rollback_id ? '整批已回退，请检查服务后复扫' : '联合更新已核实，请检查服务后复扫');
        }
      } else {
        const before = snapshot(items, approvals, target);
        const plan = await preflightBatch(target, controller.signal);
        if (!token.test(plan.plan_id) || !Number.isFinite(Date.parse(plan.expires_at))
          || plan.packages.length !== target.finding_ids.length) throw new Error('预检清单不完整，请重新预检');
        if (current()) setDraft({ asset, target, plan, snapshot: before });
      }
    } catch (error) {
      if (!current()) return;
      setDraft(undefined);
      messages.error(error instanceof Error ? error.message : '整批结果未确认，请检查事务并复扫');
      void refresh();
    } finally {
      if (inFlight.current === controller) { inFlight.current = undefined; setBusy(undefined); }
    }
  };
  const checkbox = (item: Row) => {
    const members = approvals.get(item.id)?.batch_finding_ids;
    if (!members?.length) return null;
    const checked = keys.includes(item.id);
    return <Checkbox aria-label={`选择 ${item.package_name}`} checked={checked}
      disabled={locked || (!checked && (ids.length + members.length > 12 || !!selected.length && selected[0].asset_id !== item.asset_id))}
      onChange={() => setKeys(old => checked ? old.filter(key => key !== item.id) : [...old, item.id])} />;
  };
  const rollback = (item: Row) => {
    const auth = approvals.get(item.id);
    const rollback_id = auth?.batch_rollback_id, finding_ids = auth?.batch_rollback_ids;
    if (!rollback_id || !token.test(rollback_id) || !finding_ids || finding_ids.length < 2 || finding_ids.length > 12) return null;
    return <Button danger size="small" icon={<Undo2 size={14} />} disabled={locked}
      onClick={() => void start({ finding_ids, rollback_id }, item.asset_name)}>整批回退</Button>;
  };
  const controls = <>{holder}
    {eligible ? <Space wrap>
      <Button icon={<ListChecks size={16} />} loading={busy === 'preflight'} disabled={locked || duplicate || ids.length < 2}
        onClick={() => void start({ finding_ids: ids }, selected[0].asset_name)}>联合预检</Button>
      <span>{ids.length ? `${selected[0].asset_name} · 已选 ${ids.length} 个包` : '同一资产 · 2 至 12 个包'}</span>
      {duplicate ? <span className="danger-text">同一软件包只能选择一次</span> : null}
      {ids.length ? <Button type="link" disabled={locked} onClick={() => setKeys([])}>清空选择</Button> : null}
    </Space> : null}
    {draft && active ? <BatchDialog draft={draft} changed={changed} busy={busy === 'execute'} disabled={disabled}
      close={() => setDraft(undefined)} submit={(reason, confirmation) => void start(draft.target, draft.asset, { reason, confirmation })} /> : null}
  </>;
  return { controls, checkbox, rollback, busy: !!busy || !!draft };
}

interface DialogProps {
  draft: Draft; changed: boolean; disabled: boolean; busy: boolean;
  close: () => void; submit: (reason: string, confirmation: string) => void;
}

function BatchDialog({ draft, changed, disabled, busy, close, submit }: DialogProps) {
  const [reason, setReason] = useState('');
  const [confirmation, setConfirmation] = useState('');
  const expires = Date.parse(draft.plan.expires_at);
  const [expired, setExpired] = useState(() => expires <= Date.now());
  const rollback = !!draft.target.rollback_id;
  const phrase = rollback ? '确认整批回退' : '确认联合更新';
  useEffect(() => {
    const timer = window.setTimeout(() => setExpired(true), Math.max(0, expires - Date.now()));
    return () => window.clearTimeout(timer);
  }, [expires]);
  const valid = !busy && !disabled && !expired && !changed && confirmation.trim() === phrase
    && reason.trim().length >= 2 && reason.trim().length <= 1000;
  return <Modal open width={700} title={rollback ? '整批回退软件包' : '联合更新软件包'} okText={phrase} cancelText="取消"
    okButtonProps={{ disabled: !valid, danger: true }} confirmLoading={busy} cancelButtonProps={{ disabled: busy }}
    closable={!busy} keyboard={!busy} maskClosable={false} onCancel={() => { if (!busy) close(); }}
    onOk={() => { if (valid && Date.now() < expires) submit(reason.trim(), confirmation.trim()); }}>
    <p><strong>{draft.asset}</strong> · 共 {draft.plan.packages.length} 个包 · 预检有效至 {new Date(expires).toLocaleTimeString()}</p>
    <Table<BatchPlan['packages'][number]> rowKey="name" size="small" pagination={false} tableLayout="fixed"
      dataSource={draft.plan.packages} scroll={{ y: 250 }} style={{ overflowWrap: 'anywhere' }} columns={[
        { title: '软件包', dataIndex: 'name' }, { title: '管理器 / 架构', render: (_, row) => `${row.manager.toUpperCase()} · ${row.arch}` },
        { title: '当前版本', dataIndex: 'before' }, { title: rollback ? '恢复版本' : '目标版本', dataIndex: 'after' },
      ]} />
    {changed || expired ? <Alert type="error" showIcon message="清单已变化或预检已过期，请重新预检" />
      : <Alert type="warning" showIcon message={rollback ? '整批回退可能重新引入漏洞，无法恢复配置和数据。'
        : '所有软件包将在一次事务中更新。完成后请检查服务并复扫。'} />}
    <p>请输入确认文本：<strong>{phrase}</strong></p>
    <Input aria-label="确认文本" autoComplete="off" value={confirmation} disabled={busy}
      status={confirmation && confirmation.trim() !== phrase ? 'error' : undefined}
      onChange={event => setConfirmation(event.target.value)} />
    <Input.TextArea rows={2} maxLength={1000} aria-label="变更原因" placeholder="变更原因（2 至 1000 个字符）"
      style={{ marginTop: 12 }} value={reason} disabled={busy} onChange={event => setReason(event.target.value)} />
  </Modal>;
}
