import { platformDateTimeOptions } from '../utils/platformPreferences';
import { memo, useState, type ReactNode } from 'react';
import { Button, Drawer, Empty, Pagination, Segmented, Skeleton, Tag, Tooltip } from 'antd';
import {
  Activity, AlertTriangle, ArrowUpRight, Bell, Boxes, ListChecks, Network, RefreshCw, ScanSearch, Server, ShieldAlert,
} from 'lucide-react';

import { DashboardTrendPaths } from '../components/DashboardTrendPaths';
import { ResourceFailure } from '../components/ResourceFailure';
import { getDashboardAttention, type DashboardAttentionKind, type DashboardAttentionPage, type DashboardSections } from '../api/dashboard';
import { useDashboardSnapshot } from '../hooks/useDashboardSnapshot';
import { usePagedResource } from '../hooks/usePagedResource';
import type { PageKey } from '../App';
import type { DashboardAttentionItem, DashboardServiceHealthItem, DashboardSnapshot } from '../types/dashboard';
import type { IncidentTarget } from '../hooks/useIncidentResources';
import './overview.css';

function SectionPlaceholder({ title, loading, compact }: { title: string; loading: boolean; compact?: boolean }) {
  return <div className="preview-panel" aria-busy={loading}>
    <strong>{title}</strong>
    {loading ? <Skeleton active title={false} paragraph={{ rows: compact ? 1 : 4 }} />
      : <div className="overview-unavailable">数据暂不可用</div>}
  </div>;
}

const severityMap: Record<string, { label: string; color: string }> = {
  critical: { label: '严重', color: '#dc2626' }, high: { label: '高危', color: '#f97316' },
  medium: { label: '中危', color: '#eab308' }, low: { label: '低危', color: '#64748b' },
};
const statusLabels: Record<string, string> = {
  open: '待处理', triggered: '已触发', acknowledged: '已确认', in_progress: '处理中',
  pending_verification: '待验证', resolved: '人工登记完成', failed: '失败', unhealthy: '异常', error: '异常',
  healthy: '正常', success: '成功',
};
const attentionKindLabels: Record<string, string> = {
  alert: '告警', monitoring: '资源告警', incident: '故障', task: '任务', probe: '拨测',
};
const ATTENTION_PAGE_SIZE = 20;
const ATTENTION_PRIORITIES = ['critical', 'high', 'medium', 'low'];
function attentionRank(severity: string): number {
  const rank = ATTENTION_PRIORITIES.indexOf(severity);
  return rank < 0 ? ATTENTION_PRIORITIES.length : rank;
}
function compareAttention(a: DashboardAttentionItem, b: DashboardAttentionItem): number {
  const rank = attentionRank(a.severity) - attentionRank(b.severity);
  if (rank !== 0) return rank;
  const left = a.occurred_at ? Date.parse(a.occurred_at) : 0;
  const right = b.occurred_at ? Date.parse(b.occurred_at) : 0;
  return (Number.isFinite(right) ? right : 0) - (Number.isFinite(left) ? left : 0);
}

type Navigation = {
  onNavigate: (page: PageKey) => void;
  canNavigate: (page: PageKey, action?: 'read' | 'write') => boolean;
};
const unrestricted = () => true;
type TodoAction = (item: DashboardAttentionItem) => (() => void) | undefined;

export function DashboardPreviewPage({ onNavigate, canNavigate = unrestricted, onOpenIncident }: {
  onNavigate: Navigation['onNavigate'];
  canNavigate?: Navigation['canNavigate'];
  onOpenIncident?: (incident: IncidentTarget) => void;
  onViewFindings?: (assetId: string) => void;
  onOpenTerminal?: (assetId: string) => void;
  preview?: boolean;
}) {
  const activity = useDashboardSnapshot('operations');
  const resources = useDashboardSnapshot('services');
  const history = useDashboardSnapshot('history');
  const sections = [activity, resources, history];
  const [attentionOpen, setAttentionOpen] = useState(false);
  const todoAction: TodoAction = item => {
    const target = todoTarget(item);
    if (!canNavigate(target)) return undefined;
    return () => {
      setAttentionOpen(false);
      if (target === 'incidents' && item.kind === 'incident' && item.id && item.asset_id && onOpenIncident) {
        onOpenIncident({ id: item.id, asset_id: item.asset_id });
      } else onNavigate(target);
    };
  };
  const refresh = async () => { await Promise.all(sections.map(section => section.refresh())); };
  const pending = sections.some(section => section.loading || section.refreshing);
  const unavailable = sections.every(section => !section.data && section.error);
  const initial = sections.every(section => !section.data && section.loading);
  const titles = ['告警与待办', '服务器与业务服务', '知识库与扫描任务'];
  return <section className="dashboard-preview-page">
    <div className="preview-heading">
      <div className="overview-title">
        <div className="overview-title-block">
          <span className="overview-kicker">Operations Command Center</span>
          <div className="overview-title-row">
            <h1>综合总览</h1>
            {activity.data && resources.data && history.data && !sections.some(section => section.error) &&
              <HealthBadge operations={activity.data.operations} assets={resources.data.assets}
                service_health={resources.data.service_health} knowledge={history.data.knowledge} />}
          </div>
          <p className="overview-lead">跨资产、服务与安全的统一运行视图，先处理重要的事。</p>
        </div>
      </div>
      <div className="preview-heading-actions">
        {canNavigate('alerts') && <Button type="primary" icon={<Bell size={16} />}
          onClick={() => onNavigate('alerts')}>查看活动告警</Button>}
        {canNavigate('kubernetes-clusters') && <Button icon={<Boxes size={16} />}
          onClick={() => onNavigate('kubernetes-clusters')}>Kubernetes 集群总览</Button>}
        <Tooltip title="刷新总览"><Button aria-label="刷新总览" icon={<RefreshCw size={17} />}
          loading={pending} onClick={() => void refresh()} /></Tooltip>
      </div>
    </div>
    {unavailable
      ? <ResourceFailure title="总览数据" error={activity.error} retained={false} updatedAt={activity.updatedAt} refresh={refresh} />
      : sections.map((section, i) => <ResourceFailure key={titles[i]} title={titles[i]} {...section} retained={!!section.data} />)}
    <div hidden={unavailable} className={`dashboard-preview-data${initial ? ' is-loading' : ''}`}>
      {!unavailable && <DashboardContent activity={activity.data} resources={resources.data} history={history.data}
        loadingActivity={activity.loading} loadingResources={resources.loading} loadingHistory={history.loading}
        canNavigate={canNavigate} onNavigate={onNavigate} todoAction={todoAction} onOpenAttention={() => setAttentionOpen(true)} />}
    </div>
    {attentionOpen && <AttentionDrawer onClose={() => setAttentionOpen(false)} todoAction={todoAction} />}
  </section>;
}

function HealthBadge(snapshot: Pick<DashboardSnapshot, 'operations' | 'assets' | 'service_health' | 'knowledge'>) {
  const { operations, assets, service_health: { summary } } = snapshot;
  const healthNeedsAttention = assets.offline > 0 || operations.active_alerts > 0 || operations.active_incidents > 0
    || operations.failing_probes > 0 || snapshot.knowledge.failed_source_count > 0
    || snapshot.service_health.summary.unavailable > 0 || snapshot.service_health.summary.degraded > 0;
  const healthUnknown = assets.unknown > 0 || !assets.online || !summary.total
    || summary.unobserved > 0 || operations.unobserved_probes > 0 || snapshot.knowledge.stale;
  return <span className={`preview-health-badge ${healthNeedsAttention ? 'is-warning' : healthUnknown ? 'is-unknown' : 'is-healthy'}`}>
    <i />{healthNeedsAttention ? '需要关注' : healthUnknown ? '观测数据不足' : '运行正常'}</span>;
}

type ContentProps = Navigation & {
  activity?: DashboardSections['operations'];
  resources?: DashboardSections['services'];
  history?: DashboardSections['history'];
  loadingActivity: boolean;
  loadingResources: boolean;
  loadingHistory: boolean;
  onOpenAttention: () => void;
  todoAction: TodoAction;
};

const DashboardContent = memo(function DashboardContent({
  activity, resources, history, loadingActivity, loadingResources, loadingHistory, canNavigate, onNavigate, onOpenAttention, todoAction,
}: ContentProps) {
  const operations = activity?.operations;
  const assets = resources?.assets;
  const summary = resources?.service_health.summary;
  const shortcut = (page: PageKey) => canNavigate(page) ? () => onNavigate(page) : undefined;
  const link = (page: PageKey, text: string) => canNavigate(page) && <Button type="link" onClick={shortcut(page)}>{text}</Button>;
  const todos = activity?.attention_items.slice().sort(compareAttention);
  const attentionTotal = Math.max(activity?.attention_total ?? 0, todos?.length ?? 0);
  const serviceOrder = ['unavailable', 'degraded', 'unobserved', 'healthy'];
  const services = resources?.service_health.services.slice().sort((a, b) => serviceOrder.indexOf(a.status) - serviceOrder.indexOf(b.status));
  const visibleTodos = todos?.slice(0, 5) ?? [];
  const visibleAlerts = activity?.active_alerts.slice(0, 4) ?? [];
  const visibleServices = services?.slice(0, 5) ?? [];
  const moreLink = (page: PageKey, text: string, className = 'dash-more') => {
    const open = shortcut(page);
    return <div className={className}>{open ? <button type="button" onClick={open}>{text}</button> : <span>{text}</span>}</div>;
  };
  return <>
        <div className="preview-kpi-grid">
          {operations && todos ? <><Kpi icon={<Bell size={19} />} label="活动告警" value={operations.active_alerts}
            detail={`${operations.severe_alerts} 条严重或高危 · ${operations.active_incidents} 个活动故障`}
            tone={operations.severe_alerts ? 'danger' : operations.active_alerts ? 'warning' : 'safe'} onClick={shortcut('alerts')} />
          <Kpi icon={<ListChecks size={19} />} label="当前待办" value={attentionTotal}
            detail={`${operations.pending_verification} 个漏洞待验证${attentionTotal > visibleTodos.length ? ` · 当前展示 ${visibleTodos.length} 条` : ''}`}
            tone={todos.length ? 'warning' : 'neutral'} onClick={() => document.getElementById('overview-todos')?.focus()} />
          </> : <><SectionPlaceholder title="活动告警" loading={loadingActivity} compact />
            <SectionPlaceholder title="当前待办" loading={loadingActivity} compact /></>}
          {resources && assets && summary ? <><Kpi icon={<Server size={19} />} label="服务器状态" value={assets.total}
            detail={`${assets.online} 在线 · ${assets.offline} 离线 · ${assets.unknown} 未知 · ${assets.disabled} 停用`}
            tone={assets.offline ? 'danger' : assets.unknown || !assets.online ? 'neutral' : 'safe'} onClick={shortcut('server-monitoring')} />
          <Kpi icon={<Network size={19} />} label="业务服务健康" value={resources.catalog.services}
            detail={`${summary.healthy} 健康 · ${summary.degraded} 降级 · ${summary.unavailable} 不可用 · ${summary.unobserved} 未观测`}
            tone={summary.unavailable ? 'danger' : summary.degraded ? 'warning' : summary.unobserved || !summary.total ? 'neutral' : 'safe'} onClick={shortcut('observability')} />
          </> : <><SectionPlaceholder title="服务器状态" loading={loadingResources} compact />
            <SectionPlaceholder title="业务服务健康" loading={loadingResources} compact /></>}
        </div>
        <div className="dash-deck dash-deck-focus">
          {activity && todos ? <PreviewPanel id="overview-todos" className="dash-panel-todos" title="统一待办" action={<Button type="link" onClick={onOpenAttention}>查看全部</Button>}>
            {visibleTodos.length ? <>
              <div className="preview-todo-list">{visibleTodos.map((item) =>
                <TodoRow item={item} open={todoAction(item)} key={`${item.kind}-${item.id}`} />)}</div>
              {attentionTotal > visibleTodos.length && <div className="dash-more"><button type="button" onClick={onOpenAttention}>还有 {attentionTotal - visibleTodos.length} 项待办，查看全部</button></div>}
            </> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无待办事项" />}
          </PreviewPanel> : <SectionPlaceholder title="统一待办" loading={loadingActivity} />}
          {resources ? <PreviewPanel className="dash-panel-risk" title="漏洞风险">
            <RiskChart data={resources.vulnerabilities} onOpen={shortcut('findings')} />
          </PreviewPanel> : <SectionPlaceholder title="漏洞风险" loading={loadingResources} />}
        </div>
        <div className="dash-deck dash-deck-ops">
          {resources ? <PreviewPanel className="dash-panel-trend" title="资源使用趋势" action={resources.resource_trends.length > 0 &&
            <span className="overview-samples">最近 {resources.resource_trends.length} 条在线采样</span>}>
            <ResourceChart data={resources.resource_trends} />
          </PreviewPanel> : <SectionPlaceholder title="资源使用趋势" loading={loadingResources} />}
          {activity ? <PreviewPanel className="dash-panel-alerts" title="服务器资源告警" action={link('alerts', '告警中心')}>
            {visibleAlerts.length ? <>
              <div className="preview-alert-list">{visibleAlerts.map((item) =>
                <div key={`${item.asset_id}-${item.metric}`}><span className="preview-alert-icon"><AlertTriangle size={15} /></span>
                  <span><strong title={item.asset_name}>{item.asset_name}</strong><small>{item.triggered_at ? `${formatTime(item.triggered_at)} 触发` : '触发时间未知'}</small></span>
                  <span className="overview-reading">{metricReading(item)}</span>
                </div>)}</div>
              {activity.active_alerts.length > visibleAlerts.length && <div className="dash-more"><span>还有 {activity.active_alerts.length - visibleAlerts.length} 条资源告警</span></div>}
            </> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无服务器资源告警" />}
          </PreviewPanel> : <SectionPlaceholder title="服务器资源告警" loading={loadingActivity} />}
        </div>
        <div className="dash-deck dash-deck-service">
          {summary && services ? <PreviewPanel className="dash-panel-services" title="服务运行态势" action={link('observability', '进入服务监控')}>
            <div className="preview-health-summary"><HealthStat label="健康" value={summary.healthy} tone="safe" /><HealthStat label="降级" value={summary.degraded} tone="warning" /><HealthStat label="不可用" value={summary.unavailable} tone="danger" /><HealthStat label="未观测" value={summary.unobserved} tone="muted" /></div>
            {visibleServices.length ? <>
              <div className="preview-service-list">{visibleServices.map((item) => <ServiceRow item={item} key={item.service_id} />)}</div>
              {services.length > visibleServices.length && moreLink('observability', `还有 ${services.length - visibleServices.length} 个服务，进入服务监控`)}
            </> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无服务目录数据" />}
          </PreviewPanel> : <SectionPlaceholder title="服务运行态势" loading={loadingResources} />}
          {history ? <PreviewPanel className="dash-panel-scans" title="扫描任务" action={canNavigate('scans') && <div className="overview-scan-actions">
            {link('scans', '任务列表')}{canNavigate('scans', 'write') &&
              <Button type="primary" icon={<ScanSearch size={16} />} onClick={shortcut('scans')}>发起扫描</Button>}</div>}>
            {history.recent_scans.length ? <div className="preview-task-list">{history.recent_scans.slice(0, 5).map((item) => {
              const open = shortcut('scans');
              const content = <>
                <span><strong title={item.name}>{item.name}</strong><small>{formatTime(item.created_at)} · {item.finding_count} 个漏洞</small></span>
                <Tag color={item.status === 'completed' ? 'green' : item.status === 'failed' ? 'red' : 'default'}>{scanLabel(item.status)}</Tag>
              </>;
              return open ? <button type="button" key={item.id} onClick={open}>{content}</button> : <div key={item.id}>{content}</div>;
            })}</div> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无扫描任务" />}
          </PreviewPanel> : <SectionPlaceholder title="扫描任务" loading={loadingHistory} />}
        </div>
        <div className="dash-deck dash-deck-meta">
          {resources ? <PreviewPanel className="dash-panel-catalog" title="业务服务" action={link('cmdb', '查看业务服务')}>
            <div className="preview-catalog-stats"><CatalogStat label="业务" value={resources.catalog.businesses} /><CatalogStat label="应用" value={resources.catalog.applications} /><CatalogStat label="服务" value={resources.catalog.services} /><CatalogStat label="API" value={resources.catalog.apis} /></div>
            <div className="preview-catalog-link"><strong>{resources.catalog.linked_assets}</strong><span>台资产已关联</span><small>{resources.catalog.unlinked_assets} 台待编目</small></div>
          </PreviewPanel> : <SectionPlaceholder title="业务服务" loading={loadingResources} />}
          {history ? <PreviewPanel className="dash-panel-knowledge" title="知识库" action={link('knowledge', '查看知识库')}>
            <div className="preview-catalog-stats knowledge-counts">
              <CatalogStat label="正常数据源" value={history.knowledge.healthy_source_count} />
              <CatalogStat label="全部数据源" value={history.knowledge.source_count} />
              <CatalogStat label="同步失败" value={history.knowledge.failed_source_count} />
              <CatalogStat label="从未同步" value={history.knowledge.never_synced_source_count} />
            </div>
            <div className="overview-sync"><Tag color={history.knowledge.stale ? 'warning' : 'success'}>{history.knowledge.freshness}</Tag>
              {history.knowledge.last_sync_at && `最近同步 ${formatTime(history.knowledge.last_sync_at)}`}</div>
          </PreviewPanel> : <SectionPlaceholder title="知识库" loading={loadingHistory} />}
        </div>
  </>;
});

function PreviewPanel({ id, title, action, children, className }: { id?: string; title: string; action?: ReactNode; children: ReactNode; className?: string }) {
  return <section id={id} tabIndex={id ? -1 : undefined} aria-label={id ? title : undefined} className={`preview-panel${className ? ` ${className}` : ''}`}><div className="preview-panel-heading"><strong>{title}</strong>{action}</div>{children}</section>;
}
function Kpi({ icon, label, value, detail, tone, onClick }: { icon: ReactNode; label: string; value: number | string; detail?: string; tone: string; onClick?: () => void }) {
  const content = <><span className="preview-kpi-head"><span className="preview-kpi-icon">{icon}</span><span className="preview-kpi-label">{label}</span></span><strong>{value}</strong>{detail && <small>{detail}</small>}</>;
  const className = `preview-kpi preview-kpi-${tone}`;
  return onClick ? <button type="button" className={className} onClick={onClick}>{content}<ArrowUpRight size={16} className="preview-kpi-arrow" /></button>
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
function todoTarget(item: DashboardAttentionItem): PageKey {
  const targets: PageKey[] = ['alerts', 'incidents', 'findings', 'scans', 'cmdb', 'assets', 'observability', 'probes', 'automation'];
  return targets.includes(item.target as PageKey) ? item.target as PageKey : 'dashboard';
}
function todoPresentation(item: DashboardAttentionItem): { title: string; detail: string } {
  const metric = item.kind === 'monitoring' ? item.title.split(' · ').at(-1) : undefined;
  const title = metric ? `${item.asset_name ?? '服务器'} · ${metricLabel(metric)}` : item.title;
  const detail = metric === 'availability' ? '服务器离线' : item.detail.endsWith(` · ${item.status}`)
    ? item.detail.slice(0, -item.status.length - 3) : item.detail;
  return { title, detail };
}
function TodoRow({ item, open }: { item: DashboardAttentionItem; open?: () => void }) {
  const { title, detail } = todoPresentation(item);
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
function AttentionDrawerRow({ item, open }: { item: DashboardAttentionItem; open?: () => void }) {
  const { title, detail } = todoPresentation(item);
  const content = <>
    <span className={`attention-kind is-${item.kind}`}>{attentionKindLabels[item.kind] ?? item.kind}</span>
    <span className="attention-drawer-copy"><strong title={title}>{title}</strong><small title={detail}>{detail} · {formatTime(item.occurred_at)}</small></span>
    <Tag color={item.severity === 'critical' ? 'red' : item.severity === 'high' ? 'orange' : 'default'}>
      {statusLabels[item.status] ?? item.status}
    </Tag>
  </>;
  return open ? <button type="button" className="attention-drawer-row" onClick={open}>{content}</button>
    : <div className="attention-drawer-row">{content}</div>;
}
function AttentionDrawer({ onClose, todoAction }: { onClose: () => void; todoAction: TodoAction }) {
  const [kind, setKind] = useState<DashboardAttentionKind | 'all'>('all');
  const query = usePagedResource<DashboardAttentionPage>(
    ['dashboard', 'attention', kind],
    (targetPage, signal) => getDashboardAttention((targetPage - 1) * ATTENTION_PAGE_SIZE, ATTENTION_PAGE_SIZE, kind, signal),
    { volatile: true },
  );
  const data = query.data;
  const items = data ? data.items.slice().sort(compareAttention) : [];
  return <Drawer open onClose={onClose} title="全部待办" width="min(640px, 100vw)" className="attention-drawer"
    extra={data ? `共 ${data.total} 项` : undefined}>
    <p className="attention-drawer-intro">统一展示告警、故障、资源告警、失败任务与拨测异常；点击条目可前往对应工作页处理。</p>
    <Segmented block value={kind} onChange={(value) => { setKind(value as DashboardAttentionKind | 'all'); query.setPage(1); }} options={[
      { value: 'all', label: '全部' }, { value: 'alert', label: '告警' }, { value: 'incident', label: '故障' },
      { value: 'monitoring', label: '资源告警' }, { value: 'task', label: '任务' }, { value: 'probe', label: '拨测' },
    ]} />
    {query.error && <ResourceFailure title="全部待办" error={query.error} retained={!!data} updatedAt={query.updatedAt} refresh={query.refresh} />}
    {!data && query.loading ? <Skeleton active paragraph={{ rows: 6 }} /> : null}
    {data && data.items.length === 0 ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无待办" /> : null}
    {items.length > 0 ? <div className="attention-drawer-list">{items.map((item) =>
      <AttentionDrawerRow key={`${item.kind}-${item.id}`} item={item} open={todoAction(item)} />)}</div> : null}
    {data && data.total > ATTENTION_PAGE_SIZE ? <div className="attention-drawer-pager">
      <Pagination current={query.page} pageSize={ATTENTION_PAGE_SIZE} total={data.total} showSizeChanger={false}
        disabled={query.refreshing} onChange={query.setPage} />
    </div> : null}
  </Drawer>;
}
function ResourceChart({ data }: { data: DashboardSnapshot['resource_trends'] }) {
  const width = 640; const height = 190; const pad = 24;
  const series = [{ key: 'cpu_percent' as const, label: 'CPU', color: '#2563eb' }, { key: 'memory_percent' as const, label: '内存', color: '#14b8a6' }, { key: 'disk_percent' as const, label: '磁盘', color: '#f59e0b' }];
  if (!data.length) return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无趋势样本" />;
  const step = (width - pad * 2) / Math.max(data.length - 1, 1);
  const x = (index: number) => data.length === 1 ? width / 2 : pad + index * step;
  const y = (value: number) => height - pad - Math.min(Math.max(value, 0), 100) * (height - pad * 2) / 100;
  const last = data[data.length - 1];
  const reading = (value: number | null) => value == null ? '—' : `${value.toFixed(1)}%`;
  return <div className="preview-chart">
    <div className="preview-chart-legend">{series.map((item) => <span key={item.key}>
      <i style={{ background: item.color }} />{item.label} <b>{reading(last[item.key])}</b>
    </span>)}</div>
    <div className="overview-plot">
      <div className="preview-chart-scale"><span>100%</span><span>50%</span><span>0%</span></div>
      <svg viewBox={`0 0 ${width} ${height}`} preserveAspectRatio="none" role="img" aria-label="CPU 内存 磁盘资源趋势图">
        <defs>{series.map(item => <linearGradient key={item.key} id={`overview-area-${item.key}`} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopColor={item.color} stopOpacity="0.18" />
          <stop offset="100%" stopColor={item.color} stopOpacity="0" />
        </linearGradient>)}</defs>
        {[100, 50, 0].map(value => <line key={value} x1={pad} y1={y(value)} x2={width - pad} y2={y(value)} />)}
        <DashboardTrendPaths data={data} series={series} x={x} y={y} baseline={height - pad} />
        {data.map((row, index) => {
          const left = index === 0 ? 0 : x(index) - step / 2;
          const right = index === data.length - 1 ? width : x(index) + step / 2;
          return <g key={`${row.collected_at}-${index}`}>
            {series.map(item => {
              const value = row[item.key];
              return value != null && <circle key={item.key} cx={x(index)} cy={y(value)}
                r={data.length === 1 ? 5 : 2.5} fill={item.color} pointerEvents="none" />;
            })}
            <rect x={left} width={right - left} height={height} fill="transparent">
              <title>{[formatTime(row.collected_at), ...series.map(item => `${item.label} ${reading(row[item.key])}`)].join(' · ')}</title>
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
