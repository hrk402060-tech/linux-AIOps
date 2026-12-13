import { platformDateTimeOptions } from '../utils/platformPreferences';
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { Alert, Button, Empty, Spin, Tag, Tooltip, message } from 'antd';
import {
  Activity, AlertTriangle, ArrowUpRight, Bell, Boxes, ListChecks, Network, RefreshCw, ScanSearch, Server, ShieldAlert,
} from 'lucide-react';

import { getDashboard } from '../api/dashboard';
import type { PageKey } from '../App';
import type { DashboardAttentionItem, DashboardServiceHealthItem, DashboardSnapshot } from '../types/dashboard';
import './overview.css';

const emptySnapshot: DashboardSnapshot = {
  assets: { total: 0, online: 0, offline: 0, unknown: 0, disabled: 0 },
  vulnerabilities: { total: 0, critical: 0, high: 0, medium: 0, low: 0, confirmed: 0, manual_confirmation: 0, pending: 0 },
  scans: { total: 0, queued: 0, running: 0, completed: 0, failed: 0, success_rate: 0 },
  knowledge: {
    active_version: null, active_advisory_count: 0, last_sync_status: null, last_sync_at: null,
    freshness: '未同步', stale: true, source_count: 0, healthy_source_count: 0,
    stale_source_count: 0, failed_source_count: 0, never_synced_source_count: 0,
  },
  recent_scans: [], affected_assets: [], resource_alerts: { cpu: 0, memory: 0, disk: 0 },
  monitoring_assets: [], resource_trends: [], active_alerts: [], catalog: {
    businesses: 0, applications: 0, services: 0, apis: 0, linked_assets: 0, unlinked_assets: 0,
  }, service_health: { summary: { total: 0, healthy: 0, degraded: 0, unavailable: 0, unobserved: 0 }, services: [] },
  operations: {
    active_alerts: 0, severe_alerts: 0, active_incidents: 0, severe_incidents: 0, running_tasks: 0,
    failed_tasks: 0, enabled_schedules: 0, active_probes: 0, failing_probes: 0, unobserved_probes: 0,
    pending_verification: 0,
  }, attention_items: [], monitoring_mode: 'ssh_agentless_near_realtime',
};

const severityMap: Record<string, { label: string; color: string }> = {
  critical: { label: '严重', color: '#be3444' }, high: { label: '高危', color: '#db712f' },
  medium: { label: '中危', color: '#ca9828' }, low: { label: '低危', color: '#558781' },
};
const statusLabels: Record<string, string> = {
  open: '待处理', triggered: '已触发', acknowledged: '已确认', in_progress: '处理中',
  pending_verification: '待验证', resolved: '人工登记完成', failed: '失败', unhealthy: '异常', error: '异常',
  healthy: '正常', success: '成功',
};

export function DashboardPreviewPage({ onNavigate, canNavigate = () => true }: {
  onNavigate: (page: PageKey) => void;
  canNavigate?: (page: PageKey, action?: 'read' | 'write') => boolean;
  onViewFindings?: (assetId: string) => void;
  onOpenTerminal?: (assetId: string) => void;
  preview?: boolean;
}) {
  const [snapshot, setSnapshot] = useState(emptySnapshot);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState('');
  const [api, holder] = message.useMessage();
  const requestId = useRef(0);
  const load = useCallback(async () => {
    const current = ++requestId.current;
    setLoading(true); setLoadError('');
    try {
      const next = await getDashboard();
      if (current === requestId.current) setSnapshot(next);
    } catch (error) {
      if (current !== requestId.current) return;
      const text = error instanceof Error ? error.message : '总览数据加载失败';
      setLoadError(text); api.error(text);
    } finally {
      if (current === requestId.current) setLoading(false);
    }
  }, [api]);
  useEffect(() => {
    void load();
    const expire = () => {
      requestId.current += 1; setSnapshot(emptySnapshot);
      setLoadError('会话已失效，请重新登录'); setLoading(false);
    };
    window.addEventListener('sentinel:session-expired', expire);
    return () => { requestId.current += 1; window.removeEventListener('sentinel:session-expired', expire); };
  }, [load]);

  const { operations, assets, service_health: { summary } } = snapshot;
  const healthNeedsAttention = assets.offline > 0 || operations.active_alerts > 0 || operations.active_incidents > 0
    || operations.failing_probes > 0 || snapshot.knowledge.failed_source_count > 0
    || snapshot.service_health.summary.unavailable > 0 || snapshot.service_health.summary.degraded > 0;
  const healthUnknown = assets.unknown > 0 || !assets.online || !summary.total
    || summary.unobserved > 0 || operations.unobserved_probes > 0 || snapshot.knowledge.stale;
  const shortcut = (page: PageKey) => canNavigate(page) ? () => onNavigate(page) : undefined;
  const link = (page: PageKey, text: string) => canNavigate(page) && <Button type="link" onClick={shortcut(page)}>{text}</Button>;
  const priorities = ['critical', 'high', 'medium', 'low'];
  const priority = (severity: string) => priorities.indexOf(severity) < 0 ? priorities.length : priorities.indexOf(severity);
  const todos = [...snapshot.attention_items].sort((a, b) => priority(a.severity) - priority(b.severity));
  const serviceOrder = ['unavailable', 'degraded', 'unobserved', 'healthy'];
  const services = [...snapshot.service_health.services].sort((a, b) => serviceOrder.indexOf(a.status) - serviceOrder.indexOf(b.status));
  return <section className="dashboard-preview-page">{holder}
    <div className="preview-heading">
      <div className="overview-title"><h1>综合总览</h1>
        {!loading && !loadError && <span className={`preview-health-badge ${healthNeedsAttention ? 'is-warning' : healthUnknown ? 'is-unknown' : 'is-healthy'}`}><i />{healthNeedsAttention ? '需要关注' : healthUnknown ? '观测数据不足' : '运行正常'}</span>}
      </div>
      <div className="preview-heading-actions">
        {canNavigate('kubernetes-clusters') && <Button icon={<Boxes size={16} />} onClick={shortcut('kubernetes-clusters')}>Kubernetes 集群总览</Button>}
        <Tooltip title="刷新总览"><Button aria-label="刷新总览" icon={<RefreshCw size={17} />} loading={loading} onClick={() => void load()} /></Tooltip>
      </div>
    </div>
    <Spin spinning={loading}>
      {loadError ? <Alert type="error" showIcon message="总览数据读取失败" description={loadError} action={<Button onClick={() => void load()}>重试</Button>} /> : null}
      <div hidden={Boolean(loadError)} className={`dashboard-preview-data${loading ? ' is-loading' : ''}`}>
        <div className="preview-kpi-grid">
          <Kpi icon={<Bell size={19} />} label="活动告警" value={operations.active_alerts}
            detail={`${operations.severe_alerts} 条严重或高危 · ${operations.active_incidents} 个活动故障`}
            tone={operations.severe_alerts ? 'danger' : operations.active_alerts ? 'warning' : 'safe'} onClick={shortcut('alerts')} />
          <Kpi icon={<ListChecks size={19} />} label="当前待办" value={todos.length}
            detail={`${todos.length >= 12 ? '最近 12 条 · ' : ''}${operations.pending_verification} 个漏洞待验证`}
            tone={todos.length ? 'warning' : 'neutral'} onClick={() => document.getElementById('overview-todos')?.focus()} />
          <Kpi icon={<Server size={19} />} label="服务器状态" value={assets.total}
            detail={`${assets.online} 在线 · ${assets.offline} 离线 · ${assets.unknown} 未采集 · ${assets.disabled} 停用`}
            tone={assets.offline ? 'danger' : assets.unknown || !assets.online ? 'neutral' : 'safe'} onClick={shortcut('server-monitoring')} />
          <Kpi icon={<Network size={19} />} label="业务服务健康" value={snapshot.catalog.services}
            detail={`${summary.healthy} 健康 · ${summary.degraded} 降级 · ${summary.unavailable} 不可用 · ${summary.unobserved} 未观测`}
            tone={summary.unavailable ? 'danger' : summary.degraded ? 'warning' : summary.unobserved || !summary.total ? 'neutral' : 'safe'} onClick={shortcut('observability')} />
        </div>
        <div className="preview-main-grid">
          <PreviewPanel id="overview-todos" title="统一待办" action={link('alerts', '查看全部')}>
            {todos.length ? <div className="preview-todo-list">{todos.map((item) =>
              <TodoRow item={item} shortcut={shortcut} key={`${item.kind}-${item.id}`} />)}</div>
              : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无待办事项" />}
          </PreviewPanel>
          <PreviewPanel title="服务器资源告警" action={link('alerts', '告警中心')}>
            {snapshot.active_alerts.length ? <div className="preview-alert-list">{snapshot.active_alerts.map((item) =>
              <div key={`${item.asset_id}-${item.metric}`}><span className="preview-alert-icon"><AlertTriangle size={15} /></span>
                <span><strong title={item.asset_name}>{item.asset_name}</strong><small>{item.triggered_at ? `${formatTime(item.triggered_at)} 触发` : '触发时间未知'}</small></span>
                <span className="overview-reading">{metricReading(item)}</span>
              </div>)}</div> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无服务器资源告警" />}
          </PreviewPanel>
          <PreviewPanel title="服务运行态势" action={link('observability', '进入服务监控')}>
            <div className="preview-health-summary"><HealthStat label="健康" value={snapshot.service_health.summary.healthy} tone="safe" /><HealthStat label="降级" value={snapshot.service_health.summary.degraded} tone="warning" /><HealthStat label="不可用" value={snapshot.service_health.summary.unavailable} tone="danger" /><HealthStat label="未观测" value={snapshot.service_health.summary.unobserved} tone="muted" /></div>
            {services.length ? <div className="preview-service-list">{services.map((item) => <ServiceRow item={item} key={item.service_id} />)}</div> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无服务目录数据" />}
          </PreviewPanel>
        </div>
        <div className="preview-chart-grid">
          <PreviewPanel title="资源使用趋势" action={snapshot.resource_trends.length > 0 &&
            <span className="overview-samples">最近 {snapshot.resource_trends.length} 条在线采样</span>}>
            <ResourceChart data={snapshot.resource_trends} />
          </PreviewPanel>
          <PreviewPanel title="漏洞风险"><RiskChart data={snapshot.vulnerabilities} onOpen={shortcut('findings')} /></PreviewPanel>
        </div>
        <div className="preview-signal-grid">
          <PreviewPanel title="业务服务" action={link('cmdb', '查看业务服务')}>
            <div className="preview-catalog-stats"><CatalogStat label="业务" value={snapshot.catalog.businesses} /><CatalogStat label="应用" value={snapshot.catalog.applications} /><CatalogStat label="服务" value={snapshot.catalog.services} /><CatalogStat label="API" value={snapshot.catalog.apis} /></div>
            <div className="preview-catalog-link"><strong>{snapshot.catalog.linked_assets}</strong><span>台资产已关联</span><small>{snapshot.catalog.unlinked_assets} 台待编目</small></div>
          </PreviewPanel>
          <PreviewPanel title="知识库" action={link('knowledge', '查看知识库')}>
            <div className="preview-catalog-stats knowledge-counts">
              <CatalogStat label="正常数据源" value={snapshot.knowledge.healthy_source_count} />
              <CatalogStat label="全部数据源" value={snapshot.knowledge.source_count} />
              <CatalogStat label="同步失败" value={snapshot.knowledge.failed_source_count} />
              <CatalogStat label="从未同步" value={snapshot.knowledge.never_synced_source_count} />
            </div>
            <div className="overview-sync"><Tag color={snapshot.knowledge.stale ? 'warning' : 'success'}>{snapshot.knowledge.freshness}</Tag>
              {snapshot.knowledge.last_sync_at && `最近同步 ${formatTime(snapshot.knowledge.last_sync_at)}`}</div>
          </PreviewPanel>
        </div>
        <div className="overview-scans">
          <PreviewPanel title="扫描任务" action={canNavigate('scans') && <div className="overview-scan-actions">
            {link('scans', '任务列表')}{canNavigate('scans', 'write') &&
              <Button icon={<ScanSearch size={16} />} onClick={shortcut('scans')}>发起扫描</Button>}</div>}>
            {snapshot.recent_scans.length ? <div className="preview-task-list">{snapshot.recent_scans.slice(0, 5).map((item) => {
              const open = shortcut('scans');
              const content = <>
                <span><strong title={item.name}>{item.name}</strong><small>{formatTime(item.created_at)} · {item.finding_count} 个漏洞</small></span>
                <Tag color={item.status === 'completed' ? 'green' : item.status === 'failed' ? 'red' : 'default'}>{scanLabel(item.status)}</Tag>
              </>;
              return open ? <button type="button" key={item.id} onClick={open}>{content}</button> : <div key={item.id}>{content}</div>;
            })}</div> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无扫描任务" />}
          </PreviewPanel>
        </div>
      </div>
    </Spin>
  </section>;
}

function PreviewPanel({ id, title, action, children }: { id?: string; title: string; action?: ReactNode; children: ReactNode }) {
  return <section id={id} tabIndex={id ? -1 : undefined} aria-label={id ? title : undefined} className="preview-panel"><div className="preview-panel-heading"><strong>{title}</strong>{action}</div>{children}</section>;
}
function Kpi({ icon, label, value, detail, tone, onClick }: { icon: ReactNode; label: string; value: number | string; detail?: string; tone: string; onClick?: () => void }) {
  const content = <><span className="preview-kpi-icon">{icon}</span><span className="preview-kpi-copy"><span>{label}</span><strong>{value}</strong></span>{detail && <small>{detail}</small>}</>;
  const className = `preview-kpi preview-kpi-${tone}`;
  return onClick ? <button type="button" className={className} onClick={onClick}>{content}<ArrowUpRight size={15} className="preview-kpi-arrow" /></button>
    : <div className={className}>{content}</div>;
}
function HealthStat({ label, value, tone }: { label: string; value: number; tone: string }) { return <div className={`preview-health-stat is-${tone}`}><span>{label}</span><strong>{value}</strong></div>; }
function CatalogStat({ label, value }: { label: string; value: number }) { return <div><span>{label}</span><strong>{value}</strong></div>; }
function ServiceRow({ item }: { item: DashboardServiceHealthItem }) {
  const labels = { healthy: '健康', degraded: '降级', unavailable: '不可用', unobserved: '未观测' };
  const detail = `${item.business_name} · ${item.asset_count} 台资产 · ${item.active_alerts} 个告警`;
  return <div className="preview-service-row"><span className={`preview-status-dot ${item.status}`} />
    <span><strong title={item.service_name}>{item.service_name}</strong><small title={detail}>{detail}</small></span>
    <Tag color={item.status === 'healthy' ? 'green' : item.status === 'degraded' ? 'orange' : item.status === 'unavailable' ? 'red' : 'default'}>{labels[item.status]}</Tag>
  </div>;
}
function TodoRow({ item, shortcut }: { item: DashboardAttentionItem; shortcut: (page: PageKey) => (() => void) | undefined }) {
  const target = ['alerts', 'incidents', 'findings', 'scans', 'cmdb', 'assets', 'observability', 'probes', 'automation'].includes(item.target) ? item.target as PageKey : 'dashboard';
  const open = shortcut(target);
  const metric = item.kind === 'monitoring' ? item.title.split(' · ').at(-1) : undefined;
  const title = metric ? `${item.asset_name ?? '服务器'} · ${metricLabel(metric)}` : item.title;
  const detail = metric === 'availability' ? '服务器离线' : item.detail.endsWith(` · ${item.status}`)
    ? item.detail.slice(0, -item.status.length - 3) : item.detail;
  const content = <>
    <span className={`preview-todo-icon is-${item.severity}`}><Activity size={14} /></span>
    <span><strong title={title}>{title}</strong><small title={detail}>{detail} · {formatTime(item.occurred_at)}</small></span>
    <Tag color={item.severity === 'critical' ? 'red' : item.severity === 'high' ? 'orange' : 'default'}>
      {statusLabels[item.status] ?? item.status}
    </Tag>
  </>;
  return open ? <button type="button" className="preview-todo-row" onClick={open}>{content}</button>
    : <div className="preview-todo-row">{content}</div>;
}
function ResourceChart({ data }: { data: DashboardSnapshot['resource_trends'] }) {
  const width = 640; const height = 190; const pad = 24;
  const series = [{ key: 'cpu_percent' as const, label: 'CPU', color: '#176f55' }, { key: 'memory_percent' as const, label: '内存', color: '#347aa3' }, { key: 'disk_percent' as const, label: '磁盘', color: '#c27a2c' }];
  if (!data.length) return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无趋势样本" />;
  const step = (width - pad * 2) / Math.max(data.length - 1, 1);
  const x = (index: number) => data.length === 1 ? width / 2 : pad + index * step;
  const y = (value: number) => height - pad - Math.min(Math.max(value, 0), 100) * (height - pad * 2) / 100;
  const last = data[data.length - 1];
  return <div className="preview-chart">
    <div className="preview-chart-legend">{series.map((item) => <span key={item.key}>
      <i style={{ background: item.color }} />{item.label} <b>{last[item.key].toFixed(1)}%</b>
    </span>)}</div>
    <div className="overview-plot">
      <div className="preview-chart-scale"><span>100%</span><span>50%</span><span>0%</span></div>
      <svg viewBox={`0 0 ${width} ${height}`} preserveAspectRatio="none" role="img" aria-label="CPU 内存 磁盘资源趋势图">
        {[100, 50, 0].map(value => <line key={value} x1={pad} y1={y(value)} x2={width - pad} y2={y(value)} />)}
        {series.map((item) => <polyline key={item.key} points={data.map((row, index) => `${x(index)},${y(row[item.key])}`).join(' ')}
          style={{ stroke: item.color }} vectorEffect="non-scaling-stroke" />)}
        {data.map((row, index) => {
          const left = index === 0 ? 0 : x(index) - step / 2;
          const right = index === data.length - 1 ? width : x(index) + step / 2;
          return <g key={`${row.collected_at}-${index}`}>
            {series.map(item => <circle key={item.key} cx={x(index)} cy={y(row[item.key])}
              r={data.length === 1 ? 5 : 2.5} fill={item.color} pointerEvents="none" />)}
            <rect x={left} width={right - left} height={height} fill="transparent">
              <title>{[formatTime(row.collected_at), ...series.map(item => `${item.label} ${row[item.key]}%`)].join(' · ')}</title>
            </rect>
          </g>;
        })}
      </svg>
    </div>
    <div className="overview-chart-times"><span>{formatTime(data[0].collected_at)}</span>
      {data.length > 1 && <span>{formatTime(last.collected_at)}</span>}</div>
  </div>;
}
function RiskChart({ data, onOpen }: { data: DashboardSnapshot['vulnerabilities']; onOpen?: () => void }) {
  const items = [['critical', data.critical], ['high', data.high], ['medium', data.medium], ['low', data.low] ] as const;
  const max = Math.max(...items.map(([, value]) => value), 1);
  return <div className="preview-risk-chart"><div className="preview-risk-total"><strong>{data.pending}</strong><span>待处理漏洞</span><small>{data.manual_confirmation} 个需人工确认</small></div><div className="preview-risk-bars">{items.map(([key, count]) => <div key={key}><span className="preview-risk-label"><i style={{ background: severityMap[key].color }} />{severityMap[key].label}</span><div><b style={{ width: `${count / max * 100}%`, background: severityMap[key].color }} /></div><strong>{count}</strong></div>)}</div>{onOpen && <Button type="link" icon={<ShieldAlert size={15} />} onClick={onOpen}>进入漏洞治理</Button>}</div>;
}
function formatTime(value: string | null) { return value ? new Intl.DateTimeFormat('zh-CN', platformDateTimeOptions({ month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false })).format(new Date(value)) : '未采集'; }
function metricLabel(metric: string) { return ({ cpu_percent: 'CPU', memory_percent: '内存', disk_percent: '磁盘', load_1m: '负载', availability: '可用性', swap_percent: '交换空间', inode_percent: '索引节点' } as Record<string, string>)[metric] ?? metric; }
function metricReading(item: DashboardSnapshot['active_alerts'][number]) {
  if (item.metric === 'availability') return item.value === 0 ? '服务器离线' : '可用性异常';
  const unit = item.metric.endsWith('_percent') ? '%' : '';
  return <>{metricLabel(item.metric)} {item.value.toFixed(1)}{unit}<small>阈值 {item.threshold.toFixed(1)}{unit}</small></>;
}
function scanLabel(status: string) { return ({ queued: '排队', scanning: '扫描中', aggregating: '汇总', completed: '完成', failed: '失败', cancelled: '取消' } as Record<string, string>)[status] ?? status; }
