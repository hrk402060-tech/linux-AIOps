import { platformDateTimeOptions } from '../utils/platformPreferences';
import { useMemo, type ReactNode } from 'react';
import { Button, Empty, Input, Select, Skeleton, Tag, Tooltip } from 'antd';
import { Activity, Cpu, HardDrive, MemoryStick, RefreshCw, Server } from 'lucide-react';

import { getMonitoringSummary, type MonitoringSummary } from '../api/monitoring';
import type { DashboardMonitoringAsset } from '../types/dashboard';
import { usePageState, useResource } from '../hooks/useResource';
import { ResourceFailure } from '../components/ResourceFailure';

const statusLabels: Record<string, { label: string; color: string }> = {
  online: { label: '在线', color: 'green' }, offline: { label: '离线', color: 'red' },
  uncollected: { label: '未采集', color: 'default' }, disabled: { label: '停用', color: 'gold' },
};

export function ServerMonitoringPage() {
  const [query, setQuery] = usePageState('monitoring:summary:query', '');
  const [status, setStatus] = usePageState<string | undefined>('monitoring:summary:status', undefined);
  const { data, loading, error, updatedAt, refresh, refreshing } = useResource(
    ['monitoring', 'summary'], getMonitoringSummary, { staleMs: 10_000, maxAgeMs: 120_000 },
  );
  const assets = useMemo(() => data?.monitoring_assets.filter((item) => {
    const text = `${item.asset_name} ${item.host}`.toLocaleLowerCase();
    return (!query.trim() || text.includes(query.trim().toLocaleLowerCase()))
      && (!status || item.connection_status === status);
  }), [data?.monitoring_assets, query, status]);

  return <section className="server-monitoring-page">
    <div className="page-heading">
      <div><h1>服务器监控</h1></div>
      <div className="page-heading-actions"><Tooltip title="SSH 无 Agent，数据为准实时采集"><Tag color="blue">准实时</Tag></Tooltip><Button aria-label="刷新服务器监控" icon={<RefreshCw size={16} />} loading={loading || refreshing} onClick={() => void refresh()}>刷新</Button></div>
    </div>
    <ResourceFailure title="服务器监控" error={error} retained={!!data} updatedAt={updatedAt} refresh={refresh} />
      <div className="server-monitoring-content">
        {data ? <div className="server-monitoring-kpis">
          <MonitorKpi label="服务器总数" value={data.assets.total} tone="neutral" icon={<Server size={18} />} />
          <MonitorKpi label="在线" value={data.assets.online} tone="safe" icon={<Activity size={18} />} />
          <MonitorKpi label="离线" value={data.assets.offline} tone="danger" icon={<HardDrive size={18} />} />
          <MonitorKpi label="未采集 / 停用" value={data.assets.unknown + data.assets.disabled} tone="warning" icon={<Cpu size={18} />} />
          <AttentionKpi assets={data.monitoring_assets} />
        </div> : loading && <Skeleton active paragraph={{ rows: 1 }} />}
        <div className="server-monitoring-toolbar">
          <Input allowClear value={query} onChange={(event) => setQuery(event.target.value)} placeholder="搜索服务器名称或 IP" />
          <Select allowClear value={status} onChange={setStatus} placeholder="全部状态" options={Object.entries(statusLabels).map(([value, item]) => ({ value, label: item.label }))} />
        </div>
        {data && assets?.length === 0 ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={data.monitoring_assets.length ? '没有符合筛选条件的服务器' : '暂无服务器监控数据，请先添加服务器并完成 SSH 连通性检查'} /> : null}
        <div className="server-monitoring-grid">{assets?.map((asset) => <ServerCard key={asset.asset_id} asset={asset} />)}</div>
        <section className="server-monitoring-trend panel">
          <div className="panel-heading"><div><strong>资源趋势</strong><span>最近采集的 CPU、内存和磁盘使用率</span></div></div>
          {data ? <ResourceTrend data={data.resource_trends} /> : loading && <Skeleton active />}
        </section>
      </div>
  </section>;
}

function AttentionKpi({ assets }: { assets: DashboardMonitoringAsset[] }) {
  const count = assets.filter(item => item.connection_status !== 'online' || item.stale || item.active_alerts > 0).length;
  return <MonitorKpi label="需要关注" value={count} tone={count ? 'danger' : 'safe'} icon={<MemoryStick size={18} />} />;
}
function MonitorKpi({ label, value, tone, icon }: { label: string; value: number; tone: string; icon: ReactNode }) {
  return <div className={`server-monitoring-kpi is-${tone}`}><span>{icon}</span><div><small>{label}</small><strong>{value}</strong></div></div>;
}
function ServerCard({ asset }: { asset: DashboardMonitoringAsset }) {
  const state = statusLabels[asset.connection_status] ?? statusLabels.uncollected;
  return <article className="server-monitoring-card">
    <div className="server-monitoring-card-head"><div><strong>{asset.asset_name}</strong><small>{asset.host}</small></div><Tag color={state.color}>{state.label}</Tag></div>
    <div className="server-monitoring-card-meta"><span className={`server-monitoring-dot is-${asset.connection_status}`} />{asset.stale ? '数据陈旧' : asset.collected_at ? `最近采集 ${formatTime(asset.collected_at)}` : '等待首次采集'}<span>{asset.active_alerts ? `${asset.active_alerts} 个告警` : '无活动告警'}</span></div>
    <div className="server-monitoring-metrics"><Metric label="CPU" value={metric(asset, 'cpu_percent')} /><Metric label="内存" value={metric(asset, 'memory_percent')} /><Metric label="磁盘" value={metric(asset, 'disk_percent')} /><Metric label="负载" value={metric(asset, 'load_1m')} /></div>
    <div className="server-monitoring-card-foot"><span>待处理漏洞 {asset.pending_vulnerabilities}</span><span>严重 {asset.critical} · 高危 {asset.high}</span></div>
  </article>;
}
function Metric({ label, value }: { label: string; value: number | null }) {
  const safe = value === null ? 0 : Math.min(Math.max(value, 0), 100);
  return <div><div className="server-monitoring-metric-label"><span>{label}</span><strong>{value === null ? '-' : `${value.toFixed(1)}${label === '负载' ? '' : '%'}`}</strong></div><i><b style={{ width: `${value === null ? 0 : safe}%` }} /></i></div>;
}
function ResourceTrend({ data }: { data: MonitoringSummary['resource_trends'] }) {
  if (!data.length) return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无趋势样本" />;
  const width = 760; const height = 180; const pad = 18;
  const point = (index: number, value: number) => `${pad + (index * (width - pad * 2)) / Math.max(data.length - 1, 1)},${height - pad - (Math.min(Math.max(value, 0), 100) * (height - pad * 2)) / 100}`;
  const series = [{ key: 'cpu_percent' as const, label: 'CPU', color: '#277655' }, { key: 'memory_percent' as const, label: '内存', color: '#347aa3' }, { key: 'disk_percent' as const, label: '磁盘', color: '#c27a2c' }];
  return <div className="server-monitoring-chart">
    <div className="server-monitoring-legend">{series.map((item) => <span key={item.key}><i style={{ background: item.color }} />{item.label}</span>)}</div>
    <svg viewBox={`0 0 ${width} ${height}`} role="img" aria-label="服务器资源趋势图">
      {[pad, height / 2, height - pad].map(y => <line key={y} x1={pad} y1={y} x2={width - pad} y2={y} />)}
      {series.map(item => {
        const groups: string[][] = [[]];
        data.forEach((row, index) => {
          const value = row[item.key];
          if (value == null) groups.push([]);
          else groups[groups.length - 1].push(point(index, value));
        });
        return groups.map((points, i) => points.length > 0 &&
          <polyline key={`${item.key}-${i}`} points={points.join(' ')} style={{ stroke: item.color }} />);
      })}
    </svg>
  </div>;
}
function metric(asset: DashboardMonitoringAsset, key: string) { const value = asset.metrics[key]; return typeof value === 'number' ? value : null; }
function formatTime(value: string) { return new Intl.DateTimeFormat('zh-CN', platformDateTimeOptions({ month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false })).format(new Date(value)); }
