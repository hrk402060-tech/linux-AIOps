import { formatPlatformDateTime } from '../../utils/platformPreferences';
import { useEffect, useRef, useState } from 'react';
import { Alert, Button, Checkbox, Input, List, Modal, Segmented, Select, Tooltip } from 'antd';
import { ClockArrowUp, Eye, KeyRound, Plus, RefreshCw, ShieldOff, TestTube2 } from 'lucide-react';
import type { AuthUser } from '../../api/auth';
import { getAssets } from '../../api/assets';
import {
  DiagnosticApiError, getDiagnosticGrantAudit, getDiagnosticGrants, renewKubernetesGrant, revokeDiagnosticGrant, saveDiagnosticGrant,
  testDiagnosticGrant,
  type DiagnosticGrant, type DiagnosticGrantAudit, type DiagnosticGrantInput, type DiagnosticGrantList,
} from '../../api/diagnostics';
import type { Asset } from '../../types/asset';
import { DiagnosticGrantForm } from './DiagnosticGrantForm';
import { KubernetesGrantForm } from './KubernetesGrantForm';
import { KubernetesGrantRenewalDialog } from './KubernetesGrantRenewalDialog';
import { DockerGrantForm } from './DockerGrantForm';
import { MySQLGrantForm } from './MySQLGrantForm';
import { RedisGrantForm } from './RedisGrantForm';
import { RabbitMQGrantForm } from './RabbitMQGrantForm';
import { DiagnosticGrantListView } from './DiagnosticGrantListView';
import './diagnostic-grants.css';

const auditLabels: Record<string, string> = {
  configured: '配置授权', created: '新增授权', updated: '更新授权', revoked: '撤销授权', renewed: '授权续期',
};
const emptyList: DiagnosticGrantList = { total: 0, items: [], catalog: [] };
const failureText = (error: unknown) => error instanceof Error ? error.message : '只读诊断授权请求失败';

export function DiagnosticGrantsTab({ currentUser, initialAssetId, initialRenewalDue = false }: {
  currentUser: Pick<AuthUser, 'role'>; initialAssetId?: string; initialRenewalDue?: boolean;
}) {
  const [data, setData] = useState(emptyList);
  const [assets, setAssets] = useState<Asset[]>([]);
  const [page, setPage] = useState(1);
  const [assetFilter, setAssetFilter] = useState<string | undefined>(initialAssetId);
  const [renewalDue, setRenewalDue] = useState(initialRenewalDue);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [authoritative, setAuthoritative] = useState(false);
  const [formOpen, setFormOpen] = useState(false);
  const [formKind, setFormKind] = useState<'linux' | 'kubernetes' | 'docker' | 'mysql' | 'redis' | 'rabbitmq'>('linux');
  const [editing, setEditing] = useState<DiagnosticGrant | null>(null);
  const [renewing, setRenewing] = useState<DiagnosticGrant | null>(null);
  const [clock, setClock] = useState(Date.now);
  const [revoking, setRevoking] = useState<DiagnosticGrant | null>(null);
  const [testing, setTesting] = useState<DiagnosticGrant | null>(null);
  const [audit, setAudit] = useState<{ grant: DiagnosticGrant; items: DiagnosticGrantAudit[] } | null>(null);
  const [auditLoading, setAuditLoading] = useState(false);
  const [auditError, setAuditError] = useState('');
  const generation = useRef(0);
  const auditGeneration = useRef(0);
  const inFlight = useRef(false);
  const mounted = useRef(true);
  const writable = currentUser.role === 'admin';
  const load = async () => {
    const requestId = ++generation.current;
    setLoading(true); setAuthoritative(false);
    try {
      const [next, availableAssets] = await Promise.all([getDiagnosticGrants((page - 1) * 50, assetFilter, renewalDue), getAssets('all')]);
      if (requestId !== generation.current || !mounted.current) return;
      const lastPage = Math.max(1, Math.ceil(next.total / 50));
      if (page > lastPage) { setPage(lastPage); return; }
      setData(next); setAssets(availableAssets); setAuthoritative(true);
    } catch (failure) {
      if (requestId === generation.current && mounted.current) setError(failureText(failure));
    } finally { if (requestId === generation.current && mounted.current) setLoading(false); }
  };
  useEffect(() => { mounted.current = true; void load(); return () => { generation.current += 1; }; }, [page, assetFilter, renewalDue]);
  useEffect(() => () => { mounted.current = false; auditGeneration.current += 1; }, []);
  useEffect(() => {
    const timer = window.setInterval(() => setClock(Date.now()), 60_000);
    return () => window.clearInterval(timer);
  }, []);
  useEffect(() => {
    if (!writable) { setFormOpen(false); setEditing(null); setRenewing(null); setRevoking(null); }
  }, [writable]);
  const openForm = (grant: DiagnosticGrant | null) => {
    setEditing(grant); setFormKind(grant?.kind ?? 'linux'); setError(''); setNotice(''); setFormOpen(true);
  };
  const mutate = async (operation: () => Promise<DiagnosticGrant>, success?: string) => {
    if (inFlight.current || !writable || !authoritative) return;
    inFlight.current = true; setBusy(true); setError(''); setNotice('');
    generation.current += 1;
    try {
      await operation();
      if (!mounted.current) return;
      if (success) setNotice(success);
      setFormOpen(false); setEditing(null); setRenewing(null); setRevoking(null); await load();
    } catch (failure) {
      if (!mounted.current) return;
      setError(failureText(failure));
      if (failure instanceof DiagnosticApiError && [403, 409].includes(failure.status)) {
        setFormOpen(false); setEditing(null); setRenewing(null); setRevoking(null);
      }
      await load();
    } finally { inFlight.current = false; if (mounted.current) setBusy(false); }
  };
  const showAudit = async (grant: DiagnosticGrant) => {
    const requestId = ++auditGeneration.current;
    setAudit({ grant, items: [] }); setAuditLoading(true); setAuditError('');
    try {
      const result = await getDiagnosticGrantAudit(grant.asset_id);
      if (requestId === auditGeneration.current && mounted.current) setAudit({ grant, items: result.items });
    } catch (failure) {
      if (requestId === auditGeneration.current && mounted.current) setAuditError(failureText(failure));
    } finally { if (requestId === auditGeneration.current && mounted.current) setAuditLoading(false); }
  };
  const unavailable = loading || busy || !authoritative;
  const kindSelector = !editing ? <Segmented aria-label="授权类型" value={formKind} disabled={busy}
    style={{ marginBottom: 16, maxWidth: '100%', overflowX: 'auto' }} options={[{ label: 'Linux', value: 'linux' }, { label: 'Kubernetes', value: 'kubernetes' }, { label: 'Docker', value: 'docker' }, { label: 'MySQL', value: 'mysql' }, { label: 'Redis', value: 'redis' }, { label: 'RabbitMQ', value: 'rabbitmq' }]}
    onChange={(value) => setFormKind(value as 'linux' | 'kubernetes' | 'docker' | 'mysql' | 'redis' | 'rabbitmq')} /> : undefined;
  const formAssets = assets.filter((asset) => !data.items.some((grant) => grant.asset_id === asset.id && (grant.kind ?? 'linux') !== formKind));
  const formProps = { assets: formAssets, catalog: data.catalog, initialGrant: editing, busy,
    canSubmit: authoritative && writable, kindSelector, onCancel: () => { setFormOpen(false); setEditing(null); },
    onSubmit: (payload: DiagnosticGrantInput) => void mutate(() => saveDiagnosticGrant(payload)) };
  return <section className="diagnostic-grants" aria-label="只读诊断授权">
    {error && !renewing ? <Alert type="error" showIcon message={error} closable onClose={() => setError('')} style={{ marginTop: 12 }} /> : null}
    {notice ? <Alert type="success" showIcon message={notice} closable onClose={() => setNotice('')} style={{ marginTop: 12 }} /> : null}
    <div className="grant-toolbar">
      <Select aria-label="筛选授权服务器" placeholder="全部服务器" allowClear showSearch optionFilterProp="label"
        value={assetFilter} disabled={busy} options={assets.map((item) => ({ value: item.id, label: `${item.name} · ${item.host}` }))}
        onChange={(value?: string) => { setError(''); setPage(1); setAssetFilter(value); }} />
      <Tooltip title="刷新只读授权"><Button aria-label="刷新只读授权" icon={<RefreshCw size={16} />} disabled={busy} onClick={() => { setError(''); void load(); }} /></Tooltip>
      {writable && <Checkbox checked={renewalDue} disabled={busy} onChange={(event) => {
        setError(''); setPage(1); setRenewalDue(event.target.checked);
      }}>仅看待续期</Checkbox>}
      {writable ? <Button className="grant-create" icon={<Plus size={16} />} type="primary" disabled={unavailable} onClick={() => openForm(null)}>新增只读授权</Button> : null}
    </div>
    <DiagnosticGrantListView data={data} loading={loading} page={page} onPage={setPage} busy={busy}
      authoritative={authoritative} renewalDue={renewalDue} clock={clock} actions={(item) => <>
          {writable && item.kind === 'kubernetes' && item.kubernetes_config && item.enabled
              && (item.effective_status === 'active' || item.effective_status === 'expired')
              && assets.some((asset) => asset.id === item.asset_id && asset.lifecycle_status === 'enabled')
              ? <Button className="grant-renew" aria-label={`续期 ${item.asset_name} 只读授权`}
                disabled={unavailable} icon={<ClockArrowUp size={16} />}
                onClick={() => { setError(''); setNotice(''); setRenewing(item); }}>续期</Button> : null}
          <Tooltip title="查看授权记录"><Button type="text" aria-label={`查看 ${item.asset_name} 授权记录`} icon={<Eye size={16} />} onClick={() => void showAudit(item)} /></Tooltip>
          {writable ? <>
            <Tooltip title="验证只读授权"><Button type="text" aria-label={`验证 ${item.asset_name} 只读授权`} disabled={unavailable || !item.enabled} icon={<TestTube2 size={16} />} onClick={() => { setError(''); setTesting(item); }} /></Tooltip>
            <Tooltip title="配置只读授权"><Button type="text" aria-label={`配置 ${item.asset_name} 只读授权`} disabled={unavailable || !assets.some((asset) => asset.id === item.asset_id && asset.lifecycle_status === 'enabled')} icon={<KeyRound size={16} />} onClick={() => openForm(item)} /></Tooltip>
            <Tooltip title="撤销只读授权"><Button type="text" danger aria-label={`撤销 ${item.asset_name} 只读授权`} disabled={unavailable || !item.enabled} icon={<ShieldOff size={16} />} onClick={() => { setError(''); setRevoking(item); }} /></Tooltip>
          </> : null}
      </>} />
    {formOpen ? formKind === 'kubernetes'
      ? <KubernetesGrantForm key="kubernetes" {...formProps} />
      : formKind === 'docker' ? <DockerGrantForm key="docker" {...formProps} />
      : formKind === 'mysql' ? <MySQLGrantForm key="mysql" {...formProps} />
      : formKind === 'redis' ? <RedisGrantForm key="redis" {...formProps} />
      : formKind === 'rabbitmq' ? <RabbitMQGrantForm key="rabbitmq" {...formProps} />
      : <DiagnosticGrantForm key="linux" {...formProps} /> : null}
    {renewing && writable ? <KubernetesGrantRenewalDialog grant={renewing} busy={busy} error={error}
      canSubmit={authoritative} onCancel={() => { setRenewing(null); if (authoritative) setError(''); }}
      onRenew={(payload) => void mutate(() => renewKubernetesGrant(renewing.asset_id, payload), `${renewing.asset_name} 只读授权已续期`)} /> : null}
    {revoking ? <RevokeDialog grant={revoking} busy={busy} onCancel={() => setRevoking(null)}
      onRevoke={(confirmation, reason) => void mutate(() => revokeDiagnosticGrant(revoking.asset_id, { expected_revision: revoking.revision, confirmation, reason }))} /> : null}
    {testing ? <TestDialog grant={testing} onCancel={() => setTesting(null)}
      onTest={async (confirmation, reason) => {
        try {
          const result = await testDiagnosticGrant(testing.asset_id, {
            expected_revision: testing.revision, confirmation, reason,
          });
           if (result.status === 'completed') setNotice(`授权验证通过：${result.summary}`);
          else setError(`授权验证未完成：${result.summary}`);
        } catch (failure) {
          setError(failureText(failure));
        } finally { setTesting(null); }
      }} /> : null}
    <Modal title={audit ? `${audit.grant.asset_name} · 授权记录` : '授权记录'} open={audit !== null} footer={null}
      onCancel={() => { auditGeneration.current += 1; setAudit(null); }} destroyOnHidden>
      {auditError ? <Alert type="error" showIcon message={auditError} /> : <List loading={auditLoading} dataSource={audit?.items ?? []}
        locale={{ emptyText: '暂无授权记录' }} renderItem={(item) => <List.Item><List.Item.Meta title={`${auditLabels[item.action] ?? item.action} · 版本 ${item.revision}`}
          description={<>{item.reason}<div>{item.operator} · {formatPlatformDateTime(item.created_at)}</div></>} /></List.Item>} />}
    </Modal>
  </section>;
}
function RevokeDialog({ grant, busy, onCancel, onRevoke }: {
  grant: DiagnosticGrant; busy: boolean; onCancel: () => void; onRevoke: (confirmation: string, reason: string) => void;
}) {
  const [confirmation, setConfirmation] = useState('');
  const [reason, setReason] = useState('');
  const ready = confirmation.trim() === grant.asset_name && reason.trim().length >= 3;
  return <Modal title="撤销只读诊断授权" open destroyOnHidden okText="确认撤销" onCancel={onCancel}
    confirmLoading={busy} closable={!busy} maskClosable={!busy} cancelButtonProps={{ disabled: busy }}
    okButtonProps={{ disabled: !ready || busy }} onOk={() => { if (ready && !busy) onRevoke(confirmation.trim(), reason.trim()); }}>
    <p>需输入：{grant.asset_name}</p>
    <Input aria-label="资产名称确认" value={confirmation} disabled={busy} maxLength={100} onChange={(event) => setConfirmation(event.target.value)} />
    <p>撤销原因</p><Input.TextArea aria-label="撤销原因" value={reason} disabled={busy} rows={3} maxLength={500} onChange={(event) => setReason(event.target.value)} />
  </Modal>;
}

function TestDialog({ grant, onCancel, onTest }: {
  grant: DiagnosticGrant; onCancel: () => void; onTest: (confirmation: string, reason: string) => Promise<void>;
}) {
  const [confirmation, setConfirmation] = useState('');
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  const ready = confirmation.trim() === grant.asset_name && reason.trim().length >= 3;
  return <Modal title="验证只读诊断授权" open destroyOnHidden okText="开始验证" confirmLoading={busy}
    onCancel={() => { if (!busy) onCancel(); }} closable={!busy} maskClosable={!busy}
    cancelButtonProps={{ disabled: busy }} okButtonProps={{ disabled: !ready || busy }}
    onOk={async () => { if (!ready || busy) return; setBusy(true); await onTest(confirmation.trim(), reason.trim()); }}>
    <p>需输入：{grant.asset_name}</p>
    <Input aria-label="资产名称确认" value={confirmation} disabled={busy} maxLength={100}
      onChange={(event) => setConfirmation(event.target.value)} />
    <p>验证原因</p>
    <Input.TextArea aria-label="验证原因" value={reason} disabled={busy} rows={3} maxLength={500}
      onChange={(event) => setReason(event.target.value)} />
  </Modal>;
}
