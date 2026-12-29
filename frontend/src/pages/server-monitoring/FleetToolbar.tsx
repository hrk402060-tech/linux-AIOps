import { useId } from 'react';
import { Button, Input, Select, Tooltip } from 'antd';
import { LayoutGrid, List, ListFilter, RefreshCw, Search } from 'lucide-react';

import { usePageState } from '../../hooks/useResource';
import { formatPlatformDateTime } from '../../utils/platformPreferences';
import type { FleetFilter } from './fleetSelection';
import { connectionLabels } from './values';

export function useFleetFilters() {
  const [query, setQuery] = usePageState('monitoring:query', '');
  const [group, setGroup] = usePageState<string | undefined>('monitoring:group', undefined);
  const [status, setStatus] = usePageState<string | undefined>('monitoring:status', undefined);
  const [hours, setHours] = usePageState('monitoring:hours', 24);
  const [filter, setFilter] = usePageState<FleetFilter>('monitoring:shortcut', 'all');
  const changeStatus = (value: string | undefined) => {
    if (value && ((filter === 'online' && value !== 'online')
      || (filter === 'attention' && (value === 'disabled' || value === 'maintenance')))) {
      setFilter('all');
    }
    setStatus(value);
  };
  const clear = () => {
    setQuery('');
    setGroup(undefined);
    setStatus(undefined);
    setFilter('all');
  };
  return { query, setQuery, group, setGroup, status, setStatus: changeStatus, hours, setHours, filter, setFilter, clear };
}

export function FleetToolbar({ filters, groups, updatedAt, busy, onRefresh }: {
  filters: ReturnType<typeof useFleetFilters>; groups: string[]; updatedAt: number; busy: boolean; onRefresh: () => void;
}) {
  const { group, status, query, hours, setGroup, setStatus, setQuery, setHours } = filters;
  const [expanded, setExpanded] = usePageState('monitoring:options', false);
  const id = useId();
  const active = [group, status, hours !== 24].filter(Boolean).length;
  return <>
    <div className="fleet-heading"><h1>服务器监控</h1>
      <div className="fleet-heading-actions">
        {updatedAt > 0 && <time className="fleet-updated" dateTime={new Date(updatedAt).toISOString()}
          title={formatPlatformDateTime(updatedAt, { hour12: false })}>上次刷新 {formatPlatformDateTime(updatedAt,
            { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false })}</time>}
        <Tooltip title="刷新监控数据"><Button aria-label="刷新服务器监控" icon={<RefreshCw size={16} />}
          loading={busy} onClick={onRefresh} /></Tooltip>
      </div>
    </div>
    <div className="fleet-filterbar">
      <Input aria-label="搜索服务器" prefix={<Search size={16} />} placeholder="搜索服务器名称或 IP" allowClear
        value={query} onChange={(event) => setQuery(event.target.value)} />
      <Button className="fleet-filter-toggle" aria-expanded={expanded} aria-controls={id}
        icon={<ListFilter size={16} />} onClick={() => setExpanded(!expanded)}>筛选{active ? ` (${active})` : ''}</Button>
      <div id={id} className={`fleet-options${expanded ? ' is-open' : ''}`}>
        <Select aria-label="服务器分组" placeholder="全部分组" allowClear value={group} onChange={setGroup}
          options={groups.map((value) => ({ value, label: value }))} />
        <Select aria-label="服务器状态" placeholder="全部状态" allowClear value={status} onChange={setStatus}
          options={Object.entries({ ...connectionLabels, maintenance: '维护中' }).map(([value, label]) => ({ value, label }))} />
        <Select aria-label="趋势时间范围" value={hours} onChange={setHours}
          options={[1, 6, 24].map((value) => ({ value, label: `最近 ${value} 小时` }))} />
      </div>
    </div>
  </>;
}

export function FleetViewSwitch({ compact, onChange }: { compact: boolean; onChange: (value: boolean) => void }) {
  return <div role="group" aria-label="服务器视图" className="fleet-view-switch">
    <Tooltip title="卡片视图"><button type="button" aria-label="卡片视图" aria-pressed={!compact}
      onClick={() => onChange(false)}><LayoutGrid size={16} /></button></Tooltip>
    <Tooltip title="紧凑列表"><button type="button" aria-label="紧凑列表" aria-pressed={compact}
      onClick={() => onChange(true)}><List size={17} /></button></Tooltip>
  </div>;
}
