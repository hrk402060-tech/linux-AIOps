import type { FleetAsset, ResourceKey, ResourceState } from '../../types/monitoring';
import { connection, displayState } from './values';

export type FleetFilter = 'all' | 'online' | 'attention' | 'alerts' | 'vulnerabilities';
export type FleetCounts = Record<FleetFilter | 'maintenance', number>;
const resources: ResourceKey[] = ['cpu', 'memory', 'disk', 'load'];
const severity: Record<ResourceState, number> = {
  unknown: 0, normal: 0, pending_warning: 1, warning: 2, pending_critical: 3, critical: 4,
};

function rank(asset: FleetAsset, status: string) {
  if (status === 'disabled') return -1;
  if (asset.inMaintenance) return 0;
  if (status === 'ssh' || status === 'authentication' || status === 'offline' || status === 'failed') return 5;
  if (status === 'stale' || status === 'uncollected') return 1;
  return Math.max(...resources.map(key => severity[displayState(asset, key)]));
}

export function selectFleet(scope: FleetAsset[], filter: FleetFilter) {
  const counts: FleetCounts = { all: 0, online: 0, attention: 0, alerts: 0, vulnerabilities: 0, maintenance: 0 };
  const rows: { asset: FleetAsset; priority: number }[] = [];
  for (const asset of scope) {
    const status = connection(asset);
    const priority = rank(asset, status);
    if (asset.inMaintenance) counts.maintenance += 1;
    const values = {
      all: 1, online: Number(status === 'online'),
      attention: Number(!asset.inMaintenance && status !== 'disabled' && (priority > 0 || asset.active_alerts > 0)),
      alerts: asset.active_alerts, vulnerabilities: asset.pending_vulnerabilities,
    };
    for (const key of Object.keys(values) as FleetFilter[]) counts[key] += values[key];
    if (values[filter] > 0) rows.push({ asset, priority });
  }
  rows.sort((a, b) => b.priority - a.priority || b.asset.active_alerts - a.asset.active_alerts
    || b.asset.critical - a.asset.critical || a.asset.asset_name.localeCompare(b.asset.asset_name, 'zh-CN')
    || a.asset.asset_id.localeCompare(b.asset.asset_id));
  return { counts, assets: rows.map(row => row.asset) };
}
