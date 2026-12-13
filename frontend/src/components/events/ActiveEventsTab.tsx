import { formatPlatformDateTime } from '../../utils/platformPreferences';
import { useEffect, useRef, useState } from 'react';
import {
  Alert, Button, DatePicker, Drawer, Empty, Input, InputNumber, Modal, Select, Skeleton, Switch, Tag, Tooltip, message,
} from 'antd';
import { RefreshCw, Settings } from 'lucide-react';
import type { AuthUser } from '../../api/auth';
import { getAssets } from '../../api/assets';
import {
  eventRequest, getMonitoringOverview, updateMonitoringPolicy,
  type EventAudit, type MonitoringPolicy, type SecurityEvent,
} from '../../api/events';
import type { Asset } from '../../types/asset';
import { canAccessPage } from '../../utils/pageAccess';
import { ActivityList, eventPageSize, statuses, sources, levels } from './ActivityList';
import './active-events.css';

const options = (values: Record<string, string>) =>
  Object.entries(values).map(([value, label]) => ({ value, label }));

export function ActiveEventsTab({ currentUser, initialAssetId }: { currentUser: Pick<AuthUser, 'role' | 'permissions'>; initialAssetId?: string }) {
  const [data, setData] = useState<{ items: SecurityEvent[]; total: number }>({ items: [], total: 0 });
  const [assets, setAssets] = useState<Asset[]>([]);
  const [filters, setFilters] = useState<Record<string, string>>((): Record<string, string> => initialAssetId ? { asset_id: initialAssetId } : {});
  const [page, setPage] = useState(1);
  const [grouped, setGrouped] = useState(true);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const request = useRef(0);
  const auditRequest = useRef(0);
  const [target, setTarget] = useState<SecurityEvent | null>(null);
  const [status, setStatus] = useState('acknowledged');
  const [reason, setReason] = useState('');
  const [audit, setAudit] = useState<{ event: SecurityEvent; rows: EventAudit[] | null } | null>(null);
  const [policies, setPolicies] = useState<Array<{ asset_id: string; asset_name: string; policy: MonitoringPolicy }>>([]);
  const [policyOpen, setPolicyOpen] = useState(false);
  const [policyAsset, setPolicyAsset] = useState('');
  const [policy, setPolicy] = useState<MonitoringPolicy | null>(null);
  const [messages, holder] = message.useMessage();
  const canHandle = canAccessPage(currentUser, 'alerts', 'write');
  const canEditPolicy = canHandle || canAccessPage(currentUser, 'server-monitoring', 'write');
  const failure = (error: unknown) => messages.error(error instanceof Error ? error.message : '请求失败');
  const load = async () => {
    const id = ++request.current;
    setLoading(true); setError('');
    try {
      const query = new URLSearchParams({ ...filters, page: String(page), page_size: String(eventPageSize) });
      const result = await eventRequest<typeof data>(`/api/v1/events?${query}`);
      if (request.current !== id) return;
      const lastPage = Math.max(1, Math.ceil(result.total / eventPageSize));
      if (page > lastPage) {
        request.current += 1;
        setPage(lastPage);
        return;
      }
      setData(result);
    } catch (err) {
      if (request.current === id) setError(err instanceof Error ? err.message : '事件读取失败');
    } finally { if (request.current === id) setLoading(false); }
  };
  useEffect(() => {
    void Promise.all([getAssets('active'), getMonitoringOverview()])
      .then(([nextAssets, overview]) => { setAssets(nextAssets); setPolicies(overview.assets); })
      .catch(failure);
  }, []);
  useEffect(() => { void load(); return () => { request.current += 1; }; }, [filters, page]);
  const filter = (key: string, value?: string) => {
    setPage(1);
    setFilters((current) => {
      const next = { ...current };
      if (value) next[key] = value; else delete next[key];
      return next;
    });
  };
  const save = async () => {
    if (!target || !canHandle || saving || reason.trim().length < 3) return;
    setSaving(true);
    try {
      await eventRequest(`/api/v1/events/${encodeURIComponent(target.id)}/disposition`, { status, reason });
      setTarget(null); await load();
    } catch (error) { failure(error); } finally { setSaving(false); }
  };
  const history = async (item: SecurityEvent) => {
    const id = ++auditRequest.current;
    setAudit({ event: item, rows: null });
    try {
      const rows = await eventRequest<EventAudit[]>(`/api/v1/events/${encodeURIComponent(item.id)}/audit`);
      if (id === auditRequest.current) setAudit({ event: item, rows });
    } catch (error) {
      if (id === auditRequest.current) { setAudit(null); failure(error); }
    }
  };
  const choosePolicy = (assetId: string) => {
    setPolicyAsset(assetId);
    setPolicy(policies.find((item) => item.asset_id === assetId)?.policy ?? null);
  };
  const savePolicy = async () => {
    if (!policy || !canEditPolicy || saving) return;
    setSaving(true);
    try {
      const saved = await updateMonitoringPolicy(policyAsset, policy);
      setPolicies((current) => current.map((item) => item.asset_id === policyAsset ? { ...item, policy: saved } : item));
      setPolicyOpen(false); messages.success('告警策略已更新');
    } catch (error) { failure(error); } finally { setSaving(false); }
  };
  const number = (key: keyof MonitoringPolicy, value: number | null) =>
    setPolicy((current) => current ? { ...current, [key]: value ?? 0 } : current);
  return <div className="ops-activity">{holder}
    <div className="ops-filter-bar">
      <Select allowClear showSearch optionFilterProp="label" aria-label="事件资产" placeholder="全部资产" value={filters.asset_id} options={assets.map((item) => ({ value: item.id, label: `${item.name} · ${item.host}` }))} onChange={(value) => filter('asset_id', value)} />
      <Select allowClear aria-label="事件来源" placeholder="全部来源" value={filters.source} options={options(sources)} onChange={(value) => filter('source', value)} />
      <Select allowClear aria-label="事件级别" placeholder="全部级别" value={filters.severity} options={options(levels)} onChange={(value) => filter('severity', value)} />
      <Select allowClear aria-label="处置状态" placeholder="全部处置状态" value={filters.status} options={options(statuses)} onChange={(value) => filter('status', value)} />
      <DatePicker.RangePicker onChange={(dates) => { filter('since', dates?.[0]?.startOf('day').toISOString()); filter('until', dates?.[1]?.endOf('day').toISOString()); }} />
      <div className="ops-filter-actions">
        {canEditPolicy ? <Button icon={<Settings size={16} />} onClick={() => setPolicyOpen(true)}>告警策略</Button>
          : <Tag>{currentUser.role === 'auditor' ? '审计员只读' : '只读'}</Tag>}
        <Tooltip title="刷新事件"><Button aria-label="刷新事件" loading={loading} icon={<RefreshCw size={16} />} onClick={() => void load()} /></Tooltip>
      </div>
    </div>
    {loading ? <Skeleton active paragraph={{ rows: 6 }} /> : error ?
      <Alert type="error" showIcon message={error} action={<Button onClick={() => void load()}>重试</Button>} />
      : <ActivityList {...data} page={page} onPage={setPage} grouped={grouped} onGroup={setGrouped} onHistory={history}
        onHandle={canHandle ? (item) => { setTarget(item); setReason(''); setStatus('acknowledged'); } : undefined} />}
    <Modal title="事件处置" open={target !== null} onCancel={() => setTarget(null)} onOk={() => void save()}
      confirmLoading={saving} okText="确定" cancelText="取消" okButtonProps={{ disabled: reason.trim().length < 3 }}>
      {target && <EventContext item={target} />}
      <Select aria-label="新处置状态" value={status} options={options(statuses)} onChange={setStatus} style={{ width: '100%', marginBottom: 12 }} />
      <Input.TextArea aria-label="处置原因" maxLength={2000} placeholder="处置原因（至少 3 个字符）" value={reason} onChange={(event) => setReason(event.target.value)} />
    </Modal>
    <Drawer title="事件处置记录" open={audit !== null} onClose={() => { auditRequest.current += 1; setAudit(null); }} width="min(480px, 100vw)">
      {audit && <EventContext item={audit.event} />}
      {!audit?.rows ? <Skeleton active /> : audit.rows.length ? audit.rows.map((entry, index) =>
        <div className="ops-audit-row" key={index}>
          <strong>{statuses[entry.status] ?? entry.status}</strong>
          <span>{entry.operator} · {formatPlatformDateTime(entry.created_at)}</span>
          <p>{entry.reason}</p>
        </div>) : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无处置记录" />}
    </Drawer>
    <Modal title="服务器告警策略" open={policyOpen} onCancel={() => setPolicyOpen(false)} onOk={() => void savePolicy()}
      confirmLoading={saving} okButtonProps={{ disabled: !policy }}>
      <div className="event-policy-form">
        <Select aria-label="策略服务器" placeholder="选择服务器" value={policyAsset || undefined} onChange={choosePolicy}
          options={policies.map((item) => ({ value: item.asset_id, label: item.asset_name }))} />
        {policy && <>
          <div className="event-policy-grid">
            <label>CPU %<InputNumber value={policy.cpu_threshold} min={1} max={100} onChange={(value) => number('cpu_threshold', value)} /></label>
            <label>内存 %<InputNumber value={policy.memory_threshold} min={1} max={100} onChange={(value) => number('memory_threshold', value)} /></label>
            <label>Swap %<InputNumber value={policy.swap_threshold} min={1} max={100} onChange={(value) => number('swap_threshold', value)} /></label>
            <label>磁盘 %<InputNumber value={policy.disk_threshold} min={1} max={100} onChange={(value) => number('disk_threshold', value)} /></label>
            <label>inode %<InputNumber value={policy.inode_threshold} min={1} max={100} onChange={(value) => number('inode_threshold', value)} /></label>
            <label>负载<InputNumber value={policy.load_threshold} min={0.1} max={1000} onChange={(value) => number('load_threshold', value)} /></label>
            <label>持续分钟<InputNumber value={policy.duration_minutes} min={0} max={1440} onChange={(value) => number('duration_minutes', value)} /></label>
            <label>恢复通知<Switch checked={policy.recovery_notify} onChange={(value) => setPolicy({ ...policy, recovery_notify: value })} /></label>
          </div>
          <DatePicker.RangePicker showTime aria-label="维护窗口" onChange={(dates) => setPolicy({ ...policy,
            maintenance_start: dates?.[0]?.toISOString() ?? null, maintenance_end: dates?.[1]?.toISOString() ?? null })} />
        </>}
      </div>
    </Modal>
  </div>;
}

function EventContext({ item }: { item: SecurityEvent }) {
  return <div className="ops-event-context">
    <strong>{item.title}</strong>
    <div>{item.asset_name} · {sources[item.source] ?? item.source} · {formatPlatformDateTime(item.occurred_at)}</div>
  </div>;
}
