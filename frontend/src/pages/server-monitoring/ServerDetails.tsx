import { useCallback } from 'react';
import { Alert, Button, Skeleton, Tooltip } from 'antd';
import { Info, RefreshCw, Settings2, X } from 'lucide-react';

import type { FleetAsset, MonitorSnapshot } from '../../types/monitoring';
import { collectMonitor, getMonitorHistory } from '../../api/monitoring';
import { ResourceFailure } from '../../components/ResourceFailure';
import { useMonitoringRequest } from './useMonitoringRequest';
import { useMonitoringAction } from './useMonitoringAction';
import { TrendChart } from './TrendChart';
import { CurrentValue, ResourceBadge } from './ServerCard';
import { NetworkDetails, PartitionDetails } from './DetailResources';
import { connection, connectionLabels, coreCount, displayState, metric, numeric, timestamp } from './values';

export function ServerDetails({ asset, hours, revision, gapSeconds, canManage, onEditRules, onClose, onRefresh }: {
  asset: FleetAsset; hours: number; revision: number; gapSeconds: number; canManage: boolean;
  onEditRules: () => void; onClose: () => void; onRefresh: () => void;
}) {
  const request = useCallback((signal: AbortSignal) => getMonitorHistory(asset.asset_id, hours, signal), [asset.asset_id, hours]);
  const result = useMonitoringRequest(['history', asset.asset_id, hours], request, revision);
  const collection = useMonitoringAction();
  const history = (result.data ?? []).filter((item) => item.asset_id === asset.asset_id)
    .sort((a, b) => Date.parse(a.collected_at) - Date.parse(b.collected_at));
  const cores = coreCount(asset);
  const load = metric(asset, 'load_1m');
  const rule = asset.policy.severity_rules;
  const thresholds = cores === null ? [] : [
    { value: rule.load.warning * cores, label: '关注阈值', color: '#b77909' },
    { value: rule.load.critical * cores, label: '超限阈值', color: '#dc3545' },
  ];
  const sample = (snapshot: MonitorSnapshot, key: string) => snapshot.status === 'online'
    ? numeric(snapshot.metrics[key], key.endsWith('_percent') ? 100 : Infinity) : null;
  const collect = () => collection.run(() => collectMonitor(asset.asset_id), onRefresh);
  return <section id={`monitor-detail-${asset.asset_id}`} className="fleet-details" aria-label={`${asset.asset_name} 监控详情`}>
    <div className="fleet-detail-heading"><div><h2>{asset.asset_name} <small>{asset.host}</small></h2>
      <p>最近采集 {timestamp(asset.latest_snapshot?.collected_at)} <span className={`fleet-connection is-${connection(asset)}`}><i />{connectionLabels[connection(asset)]}</span>
        <Tooltip trigger={['hover', 'click', 'focus']} title={`持续 ${rule.duration_minutes} 分钟的有效采样才确认状态，采集中断重新计时。${cores === null
          ? '核数未知，负载不判定。' : `每核负载关注 ≥ ${rule.load.warning}，超限 ≥ ${rule.load.critical}。`}`}>
          <Button type="text" size="small" aria-label="资源判定规则" icon={<Info size={15} />} />
        </Tooltip></p>
      {asset.inMaintenance && <p><span className="fleet-maintenance">维护中</span> {timestamp(asset.policy.maintenance_start)} 至 {timestamp(asset.policy.maintenance_end)}</p>}
    </div>
      <div className="fleet-detail-actions">
        {canManage ? <><Button icon={<Settings2 size={15} />} onClick={onEditRules}>资源规则</Button>
          <Button icon={<RefreshCw size={15} />} loading={collection.busy} disabled={asset.lifecycle_status !== 'enabled'} onClick={() => void collect()}>重新采集</Button></> : null}
        <Button type="text" aria-label={`收起 ${asset.asset_name} 详情`} icon={<X size={18} />} onClick={onClose} />
      </div>
    </div>
    {connection(asset) !== 'online' ? <Alert type="warning" showIcon message={`${connectionLabels[connection(asset)]}，当前指标不可用`}
      description={asset.latest_snapshot?.error_message ? `上次采集：${asset.latest_snapshot.error_message}` : undefined} /> : null}
    {collection.error ? <Alert type="error" showIcon message={collection.error} /> : null}
    <div className="fleet-current-grid">
      <CurrentValue label="CPU 使用率" value={metric(asset, 'cpu_percent')} state={displayState(asset, 'cpu')} />
      <CurrentValue label="内存使用率" value={metric(asset, 'memory_percent')} state={displayState(asset, 'memory')} />
      <CurrentValue label="最高分区使用率" value={metric(asset, 'disk_percent')} state={displayState(asset, 'disk')} />
      <div className={`fleet-current-value is-${displayState(asset, 'load')}`}><span>1 分钟负载</span>
        <strong>{load === null ? '—' : load.toFixed(2)}</strong><small>{cores === null ? '核数未知' : `${cores} 逻辑 CPU 核`}</small><ResourceBadge state={displayState(asset, 'load')} /></div>
    </div>
    <ResourceFailure title="服务器历史" {...result} retained={!!result.data} />
    {result.loading ? <Skeleton active paragraph={{ rows: 6 }} title={false} /> : null}
    {result.data && <>
        {history.length >= 500 ? <Alert type="info" showIcon message="当前仅展示最近 500 条真实样本，可缩短时间范围查看更多细节。" /> : null}
        <div className="fleet-detail-chart-grid">
          <section className="fleet-detail-section"><h3>CPU 与内存</h3>
            <TrendChart title={`${asset.asset_name} CPU 与内存趋势`} unit="%" gapSeconds={gapSeconds}
              points={history.map((row) => ({ time: row.collected_at, values: { cpu: sample(row, 'cpu_percent'), memory: sample(row, 'memory_percent') } }))}
              series={[{ key: 'cpu', label: 'CPU', color: '#0d9488' }, { key: 'memory', label: '内存', color: '#7c3aed', dash: '7 4' }]}
              thresholds={[
                { value: rule.cpu.warning, label: rule.memory.warning === rule.cpu.warning ? 'CPU/内存关注' : 'CPU 关注', color: '#b77909' },
                { value: rule.cpu.critical, label: rule.memory.critical === rule.cpu.critical ? 'CPU/内存超限' : 'CPU 超限', color: '#dc3545' },
                ...(rule.memory.warning === rule.cpu.warning ? [] : [{ value: rule.memory.warning, label: '内存关注', color: '#b77909' }]),
                ...(rule.memory.critical === rule.cpu.critical ? [] : [{ value: rule.memory.critical, label: '内存超限', color: '#dc3545' }]),
              ]} maximum={100} />
          </section>
          <section className="fleet-detail-section"><h3>系统负载 <small>{cores === null ? '核数未知' : `${cores} 逻辑核`}</small></h3>
            <TrendChart title={`${asset.asset_name} 1、5、15 分钟负载趋势`} unit="负载" gapSeconds={gapSeconds}
              points={history.map((row) => ({ time: row.collected_at, values: { one: sample(row, 'load_1m'), five: sample(row, 'load_5m'), fifteen: sample(row, 'load_15m') } }))}
              series={[{ key: 'one', label: '1 分钟', color: '#0d9488' }, { key: 'five', label: '5 分钟', color: '#7c3aed', dash: '7 4' },
                { key: 'fifteen', label: '15 分钟', color: '#c39316', dash: '2 5' }]} thresholds={thresholds} />
          </section>
        </div>
        <NetworkDetails asset={asset} history={history} gapSeconds={gapSeconds} />
      </>}
    <PartitionDetails asset={asset} />
  </section>;
}
