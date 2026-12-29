import { Fragment, useEffect, useMemo, useState, type CSSProperties } from 'react';
import { Button, Empty, Skeleton } from 'antd';

import { getFleet } from '../api/monitoring';
import type { FleetAsset } from '../types/monitoring';
import { FleetSummary } from './server-monitoring/FleetSummary';
import { FleetToolbar, FleetViewSwitch, useFleetFilters } from './server-monitoring/FleetToolbar';
import { selectFleet } from './server-monitoring/fleetSelection';
import { ServerCard } from './server-monitoring/ServerCard';
import { ServerDetails } from './server-monitoring/ServerDetails';
import { RulesModal } from './server-monitoring/RulesModal';
import { GlobalTrends } from './server-monitoring/GlobalTrends';
import { usePageState, useResource } from '../hooks/useResource';
import { ResourceFailure } from '../components/ResourceFailure';
import { useFleetFreshness } from './server-monitoring/useFleetFreshness';
import { connection } from './server-monitoring/values';
import './server-monitoring/fleet.css';

export function ServerMonitoringPreviewPage({ canManage = false }: { canManage?: boolean }) {
  const filters = useFleetFilters();
  const { query, group, status, hours, filter, setFilter } = filters;
  const [compact, setCompact] = usePageState('monitoring:compact', false);
  const [revision, setRevision] = useState(0);
  const result = useResource(['monitoring', 'fleet'], getFleet, { staleMs: 10_000, pollMs: 30_000, maxAgeMs: 120_000 });
  const fleet = useFleetFreshness(result.data ?? null, result.updatedAt);
  const { counts, assets } = useMemo(() => {
    const search = query.trim().toLocaleLowerCase();
    const scope = (fleet?.assets ?? []).filter(asset =>
      `${asset.asset_name} ${asset.host}`.toLocaleLowerCase().includes(search)
      && (!group || (asset.group_name || '未分组') === group) && (!status || connection(asset) === status));
    return selectFleet(scope, filter);
  }, [fleet, query, group, status, filter]);
  const groups = [...new Set((result.data?.assets ?? []).map((asset) => asset.group_name || '未分组'))].sort();
  const refresh = () => {
    void result.refresh();
    setRevision((value) => value + 1);
  };
  return <section className="monitor-fleet-page">
    <FleetToolbar filters={filters} groups={groups} updatedAt={result.updatedAt}
      busy={result.loading || result.refreshing} onRefresh={refresh} />
    <ResourceFailure title="服务器监控" {...result} retained={!!fleet} />
    {result.loading ? <div className="fleet-initial-loading" role="status" aria-label="正在加载服务器监控"><Skeleton active paragraph={{ rows: 8 }} /></div> : null}
    {fleet && <>
      <FleetSummary counts={counts} filter={filter} onChange={setFilter} />
      <div className="fleet-list-heading"><h2>服务器 <span>{assets.length} 台</span></h2>
        <FleetViewSwitch compact={compact} onChange={setCompact} /></div>
      {!assets.length && <Empty description={fleet.assets.length ? '没有匹配的服务器，可调整搜索或筛选条件' : '暂无服务器，请先在服务器资产添加服务器'}>
        {fleet.assets.length > 0 && <Button onClick={filters.clear}>清除筛选</Button>}
      </Empty>}
      <FleetServers assets={assets} authorized={fleet.assets} hours={hours} compact={compact} canManage={canManage}
        gapSeconds={fleet.stale_after_seconds} revision={revision} onRefresh={refresh} />
      <GlobalTrends assets={assets} hours={hours} revision={revision} />
    </>}
  </section>;
}

function FleetServers({ assets, authorized, compact, ...details }: {
  assets: FleetAsset[]; authorized: FleetAsset[]; compact: boolean; hours: number; revision: number; gapSeconds: number;
  canManage: boolean; onRefresh: () => void;
}) {
  const [selectedId, setSelectedId] = usePageState<string | null>('monitoring:selected', null);
  const [editingId, setEditingId] = useState<string | null>(null);
  const editing = details.canManage && editingId ? authorized.find(asset => asset.asset_id === editingId) : null;
  useEffect(() => {
    if (editingId && !editing) setEditingId(null);
  }, [editing, editingId]);
  useEffect(() => {
    if (selectedId && !assets.some(asset => asset.asset_id === selectedId)) setSelectedId(null);
  }, [assets, selectedId, setSelectedId]);
  return <div className={`fleet-server-grid${compact ? ' is-compact' : ''}`}>
    {assets.map((asset, index) => <Fragment key={asset.asset_id}>
      <div className="fleet-card-slot" style={{ order: index * 2 }}>
        <ServerCard asset={asset} expanded={selectedId === asset.asset_id}
          onToggle={() => setSelectedId(selectedId === asset.asset_id ? null : asset.asset_id)} />
      </div>
      {selectedId === asset.asset_id && <div className="fleet-details-slot"
        style={{ '--desktop-order': Math.floor(index / 2) * 4 + 3, '--mobile-order': index * 2 + 1 } as CSSProperties}>
        <div className="fleet-details-clip"><ServerDetails asset={asset} {...details}
          onEditRules={() => setEditingId(asset.asset_id)} onClose={() => setSelectedId(null)} /></div>
      </div>}
    </Fragment>)}
    {editing && <RulesModal key={editing.asset_id} asset={editing} onClose={() => setEditingId(null)} onSaved={details.onRefresh} />}
  </div>;
}
