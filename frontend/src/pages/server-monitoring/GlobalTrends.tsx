import { useCallback } from 'react';
import { Button, Skeleton, Tooltip } from 'antd';
import { Info } from 'lucide-react';

import { getFleetTrends } from '../../api/monitoring';
import { ResourceFailure } from '../../components/ResourceFailure';
import { useMonitoringRequest } from './useMonitoringRequest';
import { TrendChart } from './TrendChart';
import type { FleetAsset } from '../../types/monitoring';
import { metric } from './values';

export function GlobalTrends({ assets, hours, revision }: { assets: FleetAsset[]; hours: number; revision: number }) {
  const idsKey = assets.map((asset) => asset.asset_id).sort().join(',');
  const eligibleKey = assets.filter((asset) => metric(asset, 'cpu_percent') !== null
    || metric(asset, 'memory_percent') !== null).map((asset) => asset.asset_id).sort().join(',');
  const request = useCallback((signal: AbortSignal) => getFleetTrends(idsKey ? idsKey.split(',') : [], hours, signal), [idsKey, hours]);
  const result = useMonitoringRequest(['trends', idsKey, eligibleKey, hours], request, revision);
  const cpuCount = assets.filter((asset) => metric(asset, 'cpu_percent') !== null).length;
  const memoryCount = assets.filter((asset) => metric(asset, 'memory_percent') !== null).length;
  return <section className="fleet-section fleet-global-trends" aria-label="全局资源趋势">
    <div className="fleet-section-heading">
      <h2>全局资源趋势
        <Tooltip trigger={['hover', 'focus', 'click']} title="仅纳入当前在线、采集有效且有 CPU 或内存数据的服务器。每个时段取每台服务器最后一次采样，分别对有效的 CPU 和内存值等权平均。末次采样失败或缺值时不向前补值，也不计为 0。">
          <Button type="text" size="small" aria-label="趋势统计口径" icon={<Info size={15} />} />
        </Tooltip>
      </h2>
      <small>最近 {hours} 小时 · 当前有效：CPU {cpuCount} 台 / 内存 {memoryCount} 台</small>
    </div>
    <ResourceFailure title="资源趋势" {...result} retained={!!result.data} />
    {result.loading ? <Skeleton active paragraph={{ rows: 4 }} title={false} /> : null}
    {result.data && <TrendChart title="当前筛选范围 CPU 和内存趋势" unit="%" maximum={100}
        points={(result.data?.buckets ?? []).map((point) => ({ time: point.collected_at,
          values: { cpu: point.cpu_percent, memory: point.memory_percent },
          note: `CPU ${point.cpu_asset_count} 台 / 内存 ${point.memory_asset_count} 台` }))}
        series={[{ key: 'cpu', label: 'CPU 平均使用率', color: '#0d9488' }, { key: 'memory', label: '内存平均使用率', color: '#7c3aed', dash: '7 4' }]} />}
  </section>;
}
