import { formatPlatformDateTime, usePlatformTimezone } from '../../utils/platformPreferences';
import { platformDateFilters } from '../../utils/platformDateFilters';
import { useEffect, useMemo, useRef, useState } from 'react';
import dayjs, { type Dayjs } from 'dayjs';
import {
  Button, ConfigProvider, DatePicker, Drawer, Empty, Input, InputNumber, Modal, Select, Skeleton, Switch, Tag, Tooltip, message,
} from 'antd';
import { RefreshCw, Settings, Undo2 } from 'lucide-react';
import type { AuthUser } from '../../api/auth';
import { getAssets } from '../../api/assets';
import {
  eventRequest, getMonitoringOverview, updateMonitoringPolicy,
  type EventAudit, type MonitoringPolicy, type SecurityEvent,
} from '../../api/events';
import { usePageState, useResource } from '../../hooks/useResource';
import { ResourceFailure } from '../ResourceFailure';
import { PlatformDateRange } from '../PlatformDateRange';
import { canAccessPage } from '../../utils/pageAccess';
import { ActivityList, eventPageSize, statuses, sources, levels } from './ActivityList';
import './active-events.css';

const options = (values: Record<string, string>) =>
  Object.entries(values).map(([value, label]) => ({ value, label }));

interface EventPage { items: SecurityEvent[]; total: number }

function useEventList(initialAssetId?: string) {
  const [filters, setFilters] = usePageState<Record<string, string>>(initialAssetId ? null : 'events:filters',
    (): Record<string, string> => initialAssetId ? { asset_id: initialAssetId } : {});
  const [page, setPage] = usePageState(initialAssetId ? null : 'events:page', 1);
  const [grouped, setGrouped] = usePageState('events:grouped', true);
  const correctedPage = useRef<number | null>(null);
  const query = { ...platformDateFilters(filters, usePlatformTimezone()), page: String(page), page_size: String(eventPageSize) };
  const resource = useResource(['events', query],
    signal => eventRequest<EventPage>(`/api/v1/events?${new URLSearchParams(query)}`, undefined, 'GET', signal),
    { staleMs: correctedPage.current === page ? 0 : 10_000, maxAgeMs: 60_000, pollMs: 30_000 });
  const last = resource.data ? Math.max(1, Math.ceil(resource.data.total / eventPageSize)) : page;
  useEffect(() => {
    if (page <= last) return;
    // A new total invalidates the former last page and the cached replacement page.
    correctedPage.current = last;
    setPage(last);
  }, [last, page, setPage]);
  const resetPage = () => {
    correctedPage.current = null;
    setPage(1);
  };
  const filter = (key: string, value?: string) => {
    resetPage();
    setFilters((current) => {
      const next = { ...current };
      if (value) next[key] = value; else delete next[key];
      return next;
    });
  };
  return { ...resource, data: page <= last ? resource.data : undefined, loading: resource.loading || page > last,
    filters, filter, setFilters, resetPage, page, setPage, grouped, setGrouped };
}

export function ActiveEventsTab({ currentUser, initialAssetId }: { currentUser: Pick<AuthUser, 'role' | 'permissions'>; initialAssetId?: string }) {
  const { data, filters, filter, setFilters, resetPage, page, setPage, grouped, setGrouped,
    loading, refreshing, refresh, error, updatedAt } = useEventList(initialAssetId);
  const canReadAssets = canAccessPage(currentUser, 'assets');
  const assets = useResource(['assets', 'active'], signal => getAssets('active', signal), { enabled: canReadAssets });
  const [saving, setSaving] = useState(false);
  const [target, setTarget] = useState<SecurityEvent | null>(null);
  const [status, setStatus] = useState('acknowledged');
  const [reason, setReason] = useState('');
  const [audit, setAudit] = useState<SecurityEvent | null>(null);
  const history = useResource(['events', 'audit', audit?.id],
    signal => eventRequest<EventAudit[]>(`/api/v1/events/${encodeURIComponent(audit!.id)}/audit`, undefined, 'GET', signal),
    { enabled: !!audit, volatile: true, maxAgeMs: 60_000 });
  const [policyOpen, setPolicyOpen] = useState(false);
  const [messages, holder] = message.useMessage();
  const canHandle = canAccessPage(currentUser, 'alerts', 'write');
  const canEditPolicy = canHandle || canAccessPage(currentUser, 'server-monitoring', 'write');
  const failure = (error: unknown) => messages.error(error instanceof Error ? error.message : '请求失败');
  useEffect(() => {
    if (!error || !('status' in error) || ![401, 403].includes(Number(error.status))) return;
    setAudit(null); setTarget(null); setReason(''); setPolicyOpen(false);
  }, [error]);
  const save = async () => {
    if (!target || !canHandle || saving || reason.trim().length < 3) return;
    setSaving(true);
    try {
      await eventRequest(`/api/v1/events/${encodeURIComponent(target.id)}/disposition`, { status, reason }, 'POST');
      setTarget(null);
    } catch (error) { failure(error); } finally { setSaving(false); }
  };
  return <div className="ops-activity">{holder}
    <div className="ops-filter-bar">
      {canReadAssets && <Select allowClear showSearch optionFilterProp="label" aria-label="事件资产" placeholder="全部资产"
        value={filters.asset_id} loading={assets.loading} options={assets.data?.map((item) => ({ value: item.id, label: `${item.name} · ${item.host}` }))}
        onChange={(value) => filter('asset_id', value)} />}
      <Select allowClear aria-label="事件来源" placeholder="全部来源" value={filters.source} options={options(sources)} onChange={(value) => filter('source', value)} />
      <Select allowClear aria-label="事件级别" placeholder="全部级别" value={filters.severity} options={options(levels)} onChange={(value) => filter('severity', value)} />
      <Select allowClear aria-label="处置状态" placeholder="全部处置状态" value={filters.status} options={options(statuses)} onChange={(value) => filter('status', value)} />
      <PlatformDateRange filters={filters} setFilters={setFilters} onResetPage={resetPage} />
      <div className="ops-filter-actions">
        {canEditPolicy ? <Button icon={<Settings size={16} />} onClick={() => setPolicyOpen(true)}>告警策略</Button>
          : <Tag>{currentUser.role === 'auditor' ? '审计员只读' : '只读'}</Tag>}
        <Tooltip title="刷新事件"><Button aria-label="刷新事件" loading={loading || refreshing} icon={<RefreshCw size={16} />} onClick={() => void refresh()} /></Tooltip>
      </div>
    </div>
    <ResourceFailure title="资产选项" {...assets} retained={!!assets.data} />
    <ResourceFailure title="事件列表" error={error} retained={!!data} updatedAt={updatedAt} refresh={refresh} />
    {loading && <Skeleton active paragraph={{ rows: 6 }} />}
    {data && <ActivityList {...data} page={page} onPage={setPage} grouped={grouped} onGroup={setGrouped} onHistory={setAudit}
        onHandle={canHandle ? (item) => { setTarget(item); setReason(''); setStatus('acknowledged'); } : undefined} />}
    <Modal title="事件处置" open={target !== null} onCancel={() => setTarget(null)} onOk={() => void save()}
      confirmLoading={saving} okText="确定" cancelText="取消" okButtonProps={{ disabled: reason.trim().length < 3 }}>
      {target && <EventContext item={target} />}
      <Select aria-label="新处置状态" value={status} options={options(statuses)} onChange={setStatus} style={{ width: '100%', marginBottom: 12 }} />
      <Input.TextArea aria-label="处置原因" maxLength={2000} placeholder="处置原因（至少 3 个字符）" value={reason} onChange={(event) => setReason(event.target.value)} />
    </Modal>
    <Drawer title="事件处置记录" open={audit !== null} onClose={() => setAudit(null)} width="min(480px, 100vw)">
      {audit && <EventContext item={audit} />}
      <ResourceFailure title="处置记录" {...history} retained={!!history.data} />
      {history.loading && <Skeleton active />}
      {history.data && (history.data.length ? history.data.map((entry, index) =>
        <div className="ops-audit-row" key={index}>
          <strong>{statuses[entry.status] ?? entry.status}</strong>
          <span>{entry.operator} · {formatPlatformDateTime(entry.created_at)}</span>
          <p>{entry.reason}</p>
        </div>) : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无处置记录" />)}
    </Drawer>
    {canEditPolicy && <PolicyDialog open={policyOpen} onClose={() => setPolicyOpen(false)}
      onSaved={() => messages.success('告警策略已更新')} onFailure={failure} />}
  </div>;
}

type PolicyChanges = Partial<Omit<MonitoringPolicy, 'asset_id'>>;

function PolicyDialog({ open, onClose, onSaved, onFailure }: {
  open: boolean; onClose: () => void; onSaved: () => void; onFailure: (error: unknown) => void;
}) {
  const [policyAsset, setPolicyAsset] = useState('');
  const [changes, setChanges] = useState<PolicyChanges>({});
  const [pending, setPending] = useState(false);
  const [saving, setSaving] = useState(false);
  const overview = useResource(['monitoring', 'overview'], getMonitoringOverview,
    { enabled: open, staleMs: 0, maxAgeMs: 60_000 });
  const policies = overview.data?.assets ?? [];
  const saved = policies.find((item) => item.asset_id === policyAsset)?.policy;
  const policy = saved && { ...saved, ...changes };
  const choosePolicy = (assetId: string) => {
    setPolicyAsset(assetId);
    setChanges({});
    setPending(false);
  };
  useEffect(() => {
    const denied = overview.error && 'status' in overview.error && [401, 403].includes(Number(overview.error.status));
    if (policyAsset && (!open || denied || (overview.data && !saved))) choosePolicy('');
  }, [open, policyAsset, overview.data, overview.error, saved]);
  const canSave = policy && !pending && !overview.error && !overview.refreshing && Object.keys(changes).length > 0;
  const savePolicy = async () => {
    if (!canSave || saving) return;
    setSaving(true);
    try {
      await updateMonitoringPolicy(policyAsset, changes);
      onClose();
      onSaved();
    } catch (error) { onFailure(error); } finally { setSaving(false); }
  };
  const edit = (patch: PolicyChanges) => setChanges(current => ({ ...current, ...patch }));
  return <Modal title="服务器告警策略" open={open} onCancel={() => { if (!saving) onClose(); }} onOk={() => void savePolicy()}
    confirmLoading={saving} okButtonProps={{ disabled: !canSave }} cancelButtonProps={{ disabled: saving }}>
    <ResourceFailure title="告警策略" {...overview} retained={!!overview.data} />
    <ConfigProvider componentDisabled={saving}>
      <div className="event-policy-form">
        <Select aria-label="策略服务器" placeholder="选择服务器" value={saved ? policyAsset : undefined} loading={overview.loading} onChange={choosePolicy}
          options={policies.map((item) => ({ value: item.asset_id, label: item.asset_name }))} />
        {policy && <PolicyFields key={policyAsset} policy={policy} edit={edit}
          pending={pending} setPending={setPending} onFailure={onFailure} />}
      </div>
    </ConfigProvider>
  </Modal>;
}

function PolicyFields({ policy, edit, pending, setPending, onFailure }: {
  policy: MonitoringPolicy; edit: (patch: PolicyChanges) => void; onFailure: (error: unknown) => void;
  pending: boolean; setPending: (pending: boolean) => void;
}) {
  const zone = usePlatformTimezone();
  const { componentDisabled } = ConfigProvider.useConfig();
  const [revision, setRevision] = useState(0);
  const number = (key: keyof PolicyChanges, value: number | null) => edit({ [key]: value ?? 0 });
  const format = 'YYYY-MM-DD HH:mm:ss';
  const range = useMemo<[Dayjs | null, Dayjs | null] | null>(() => {
    // RangePicker compares typed dates to its values in the browser's local calendar.
    const wallTime = (value: string | null) => value ? dayjs(dayjs.utc(value).tz(zone).format(format)) : null;
    const start = wallTime(policy.maintenance_start);
    const end = wallTime(policy.maintenance_end);
    return start || end ? [start, end] : null;
  }, [policy.maintenance_start, policy.maintenance_end, zone]);
  const changeWindow = ([from, until]: [string, string]) => {
    if (!from && !until) {
      setPending(false);
      return edit({ maintenance_start: null, maintenance_end: null });
    }
    if (!from || !until) return setPending(true);
    // Interpret both wall times independently so a DST change does not shift the window.
    const first = dayjs.tz(from, zone);
    const last = dayjs.tz(until, zone);
    if (first.format(format) !== from || last.format(format) !== until || !last.isAfter(first)) {
      setPending(true);
      onFailure(new Error('维护时间无效，结束时间必须晚于开始时间'));
      return;
    }
    setPending(false);
    edit({ maintenance_start: first.toISOString(), maintenance_end: last.toISOString() });
  };
  return <>
    <div className="event-policy-grid">
      <label>CPU %<InputNumber value={policy.cpu_threshold} min={1} max={100} onChange={(value) => number('cpu_threshold', value)} /></label>
      <label>内存 %<InputNumber value={policy.memory_threshold} min={1} max={100} onChange={(value) => number('memory_threshold', value)} /></label>
      <label>Swap %<InputNumber value={policy.swap_threshold} min={1} max={100} onChange={(value) => number('swap_threshold', value)} /></label>
      <label>磁盘 %<InputNumber value={policy.disk_threshold} min={1} max={100} onChange={(value) => number('disk_threshold', value)} /></label>
      <label>inode %<InputNumber value={policy.inode_threshold} min={1} max={100} onChange={(value) => number('inode_threshold', value)} /></label>
      <label>负载<InputNumber value={policy.load_threshold} min={0.1} max={1000} onChange={(value) => number('load_threshold', value)} /></label>
      <label>持续分钟<InputNumber value={policy.duration_minutes} min={0} max={1440} onChange={(value) => number('duration_minutes', value)} /></label>
      <label>恢复通知<Switch checked={policy.recovery_notify} onChange={(recovery_notify) => edit({ recovery_notify })} /></label>
    </div>
    <div style={{ display: 'grid', gap: 6, minWidth: 0 }} onChangeCapture={() => setPending(true)}>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', minHeight: 24 }}>
        <span>维护窗口 · {zone}</span>
        {pending && <Tooltip title="撤销未确认时间"><Button type="text" size="small" aria-label="撤销未确认时间"
          icon={<Undo2 size={16} />} onClick={() => { setRevision(n => n + 1); setPending(false); }} /></Tooltip>}
      </div>
      <DatePicker.RangePicker key={revision} showTime aria-label="维护窗口" format={format} value={range}
        allowEmpty={componentDisabled ? [true, true] : undefined}
        order={false} preserveInvalidOnBlur onCalendarChange={() => setPending(true)}
        onChange={(_, times) => changeWindow(times)} />
    </div>
  </>;
}

function EventContext({ item }: { item: SecurityEvent }) {
  return <div className="ops-event-context">
    <strong>{item.title}</strong>
    <div>{item.asset_name} · {sources[item.source] ?? item.source} · {formatPlatformDateTime(item.occurred_at)}</div>
  </div>;
}
