import { formatPlatformDateTime } from '../utils/platformPreferences';
import { useEffect, useState } from 'react';
import { Alert, Button, Descriptions, Drawer, Empty, Input, Pagination, Progress, Select, Spin, Table, Tag, Tooltip } from 'antd';
import { Activity, ArrowLeft, Boxes, CircleAlert, Cpu, Database, Eye, HardDrive, Layers, List, Network, RefreshCw, Server } from 'lucide-react';
import type { LucideIcon } from 'lucide-react';
import type { AuthUser } from '../api/auth';
import { kubernetesFailureMessage, type KubernetesCluster } from '../api/kubernetes';
import type {
  KubernetesOverview, KubernetesResourceItem, KubernetesResourceKind,
} from '../api/kubernetesOverview';
import { useKubernetesOverview } from '../hooks/useKubernetesOverview';
import { useKubernetesResources } from '../hooks/useKubernetesResources';
import { usePageState } from '../hooks/useResource';
import { KubernetesCollectionTag } from './KubernetesCollectionTag';
import './kubernetesOverview.css';

const resourceLabels: Record<string, string> = {
  nodes: '节点', namespaces: '命名空间', pods: 'Pod', deployments: 'Deployment',
  statefulsets: 'StatefulSet', daemonsets: 'DaemonSet', services: 'Service', events: '事件',
  metrics: '资源指标',
};
const resourceKinds: Array<{ value: KubernetesResourceKind; label: string }> = [
  { value: 'nodes', label: 'Node' }, { value: 'namespaces', label: 'Namespace' },
  { value: 'pods', label: 'Pod' }, { value: 'deployments', label: 'Deployment' },
  { value: 'statefulsets', label: 'StatefulSet' }, { value: 'daemonsets', label: 'DaemonSet' },
  { value: 'services', label: 'Service' }, { value: 'events', label: 'Warning 事件' },
];
const stats: Array<{
  key: keyof KubernetesOverview['counts']; title: string; resource: KubernetesResourceKind;
  icon: LucideIcon;
}> = [
  { key: 'nodes', title: '节点', resource: 'nodes', icon: Server },
  { key: 'namespaces', title: '命名空间', resource: 'namespaces', icon: Layers },
  { key: 'pods', title: 'Pod', resource: 'pods', icon: Boxes },
  { key: 'services', title: 'Service', resource: 'services', icon: Network },
  { key: 'deployments', title: 'Deployment', resource: 'deployments', icon: Activity },
  { key: 'statefulsets', title: 'StatefulSet', resource: 'statefulsets', icon: Database },
  { key: 'daemonsets', title: 'DaemonSet', resource: 'daemonsets', icon: HardDrive },
  { key: 'warning_events', title: 'Warning 事件', resource: 'events', icon: CircleAlert },
];
function date(value: string | null | undefined): string {
  return value && Number.isFinite(Date.parse(value)) ? formatPlatformDateTime(value) : '—';
}
function numeric(value: number | null | undefined, digits = 2): string {
  return typeof value === 'number' && Number.isFinite(value) ? value.toFixed(digits) : '—';
}
function bytes(value: number | null | undefined): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return '—';
  return `${(value / 1073741824).toFixed(2)} GiB`;
}
function useMetricExpiry(value: string | undefined): boolean {
  const [, setExpiredAt] = useState(0);
  const expiry = value ? Date.parse(value) : NaN;
  useEffect(() => {
    const delay = expiry - Date.now();
    if (!Number.isFinite(delay) || delay <= 0) return;
    const timer = window.setTimeout(() => setExpiredAt(expiry), delay);
    return () => window.clearTimeout(timer);
  }, [expiry]);
  return Date.now() >= expiry;
}
function resourceHint(data: KubernetesOverview | null, resource: string): string {
  const summary = data?.resources[resource];
  if (!summary || summary.state === 'unobserved') return '未采集';
  if (summary.state === 'partial') return `已观测 ${summary.observed_count} 条 · 总数未知`;
  return summary.state === 'failed' ? '读取失败' : '完整清单';
}
function Usage({ title, value, detail }: { title: string; value: number | null | undefined; detail: string }) {
  const valid = typeof value === 'number' && Number.isFinite(value);
  const color = valid && value >= 90 ? '#dc2626' : valid && value >= 70 ? '#d97706' : '#0d9488';
  return <div className="k8s-usage">
    <div><Cpu size={17} /><span>{title}</span><strong>{valid ? `${value.toFixed(1)}%` : '—'}</strong></div>
    {valid ? <Progress percent={Math.min(100, value)} strokeColor={color} showInfo={false} size="small" />
      : <div className="k8s-unknown-meter" aria-label={`${title}数据不可用`} />}
    <small>{detail}</small>
  </div>;
}
function resourceStatus(item: KubernetesResourceItem): string {
  if (typeof item.ready === 'boolean') return item.ready ? 'Ready' : 'NotReady';
  for (const key of ['phase', 'reason', 'service_type']) {
    if (typeof item[key] === 'string') return item[key] as string;
  }
  const ready = item.ready_replicas;
  const desired = item.desired_replicas;
  if (typeof ready === 'number' && typeof desired === 'number') return `${ready}/${desired} Ready`;
  return '—';
}
function resourceDetailValue(value: unknown): string {
  if (value === null || value === undefined || value === '') return '—';
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
}

function nodeInternalAddresses(value: unknown): string {
  if (!Array.isArray(value)) return '—';
  const addresses = value.flatMap((entry: unknown) =>
    entry && typeof entry === 'object' && 'type' in entry && entry.type === 'InternalIP'
      && 'address' in entry && typeof entry.address === 'string' && entry.address ? [entry.address] : [],
  );
  return [...new Set(addresses)].join('、') || '—';
}

function ResourceDetailFields({ item, observedAt, node }: {
  item: KubernetesResourceItem; observedAt: string | null; node: boolean;
}) {
  const technical = <Descriptions column={1} size="small" bordered>
    {Object.entries(item).filter(([key]) => !node || !['name', 'ready', 'kubelet_version'].includes(key)).map(([key, value]) =>
      <Descriptions.Item key={key} label={key}>{resourceDetailValue(value)}</Descriptions.Item>)}
  </Descriptions>;
  if (!node) return <><div className="k8s-statusline k8s-times">采集时间 {date(observedAt)}</div>{technical}</>;
  return <>
    <Descriptions column={1} size="small" bordered>
      <Descriptions.Item label="节点">{item.name}</Descriptions.Item>
      <Descriptions.Item label="就绪状态">
        <Tag color={item.ready === true ? 'success' : item.ready === false ? 'error' : 'default'}>
          {item.ready === true ? '已就绪' : item.ready === false ? '未就绪' : '未知'}
        </Tag>
      </Descriptions.Item>
      <Descriptions.Item label="内部 IP">{nodeInternalAddresses(item.addresses)}</Descriptions.Item>
      <Descriptions.Item label="Kubelet 版本">{resourceDetailValue(item.kubelet_version)}</Descriptions.Item>
      <Descriptions.Item label="采集时间">{date(observedAt)}</Descriptions.Item>
    </Descriptions>
    <details className="k8s-technical-fields">
      <summary>技术字段</summary>
      {technical}
    </details>
  </>;
}

export function KubernetesOverviewPage({ currentUser, initialCluster, onOpenConnections }: {
  currentUser: Pick<AuthUser, 'role'>; initialCluster?: KubernetesCluster | Pick<KubernetesCluster, 'id'>;
  onOpenConnections: () => void;
}) {
  const allowed = currentUser.role === 'admin';
  const view = useKubernetesOverview(allowed, initialCluster);
  const stateKey = (field: string) => allowed && !(initialCluster && 'revision' in initialCluster)
    ? `kubernetes:inventory:${field}` : null;
  const [resourceTab, setResourceTab] = usePageState(stateKey('tab'), 'summary');
  const [resourceKind, setResourceKind] = usePageState<KubernetesResourceKind>(stateKey('kind'), 'nodes');
  const [resourceSearch, setResourceSearch] = usePageState(stateKey('search'), '');
  const [resourceNamespace, setResourceNamespace] = usePageState(stateKey('namespace'), '');
  const [resourceStatusFilter, setResourceStatusFilter] = usePageState(stateKey('status'), '');
  const resources = useKubernetesResources(
    view.selectedId, view.data?.snapshot_run_id, resourceKind,
    { search: resourceSearch, namespace: resourceNamespace, status: resourceStatusFilter },
    allowed && resourceTab === 'resources',
  );
  const { data, cluster } = view;
  const sampleExpired = useMetricExpiry(data?.metrics.expires_at);
  if (!allowed) return <Alert showIcon type="info" message="当前阶段仅管理员可查看 Kubernetes 集群总览。" />;
  const stale = data?.freshness === 'stale' || Boolean(view.error && data);
  const disabled = cluster && cluster.lifecycle !== 'active';
  const metrics = data?.metrics;
  const fromPrometheus = metrics?.source === 'prometheus';
  const state = data?.collection_state ?? 'unobserved';
  const expiredMetrics = metrics?.expired || sampleExpired || stale || disabled || data?.freshness !== 'fresh'
    || state === 'failed' || state === 'cancelled';
  const warnings = data?.warnings ?? [];
  const counts = data?.counts;
  const unavailableMetrics = !metrics || metrics.state === 'unavailable';
  const usage = expiredMetrics || unavailableMetrics ? undefined : metrics;
  const nativeReason = metrics?.native_error_code
    ? `：${kubernetesFailureMessage(metrics.native_error_code, '原因未确认')}` : '';
  const fallback = state === 'partial' && fromPrometheus
    ? unavailableMetrics ? 'Prometheus 指标也不可用' : !usage ? 'Prometheus 样本已过期'
      : `Prometheus 覆盖 ${usage.covered_nodes} / ${usage.total_nodes ?? '—'} 个节点`
    : null;
  const metricStatus = <Tag color={unavailableMetrics ? 'default' : expiredMetrics || metrics?.state === 'partial' ? 'gold' : 'green'}>
    {unavailableMetrics ? '指标不可用' : expiredMetrics ? '指标已过期' : metrics?.state === 'partial' ? '指标部分覆盖' : '指标已采集'}
  </Tag>;
  const openResources = (kind = resourceKind) => {
    if (kind !== resourceKind) {
      setResourceKind(kind);
      setResourceStatusFilter('');
      setResourceNamespace('');
      setResourceSearch('');
    }
    setResourceTab('resources');
  };
  return <section className="k8s-overview" aria-label="Kubernetes 集群总览" data-snapshot-id={data?.snapshot_run_id ?? undefined}>
    <div className="page-heading">
      <h1>集群总览</h1>
      <div className="k8s-heading-actions">
        {resourceTab === 'resources'
          ? <Button icon={<ArrowLeft size={16} />} onClick={() => setResourceTab('summary')}>返回总览</Button>
          : <Button icon={<List size={16} />} disabled={!view.selectedId} onClick={() => openResources()}>资源清单</Button>}
        <Button type="primary" icon={<RefreshCw size={16} />} aria-label="采集最新数据"
          loading={view.busy} disabled={!view.writable || view.busy || view.collecting}
          onClick={() => void view.refresh()}>采集最新数据</Button>
      </div>
    </div>
    <div className="k8s-controls">
      <Select aria-label="选择 Kubernetes 集群" value={view.selectedId || undefined}
        placeholder="选择集群" loading={view.listLoading} disabled={view.busy}
        options={view.clusters.map((item) => ({ value: item.id,
          label: `${item.name}${item.lifecycle === 'active' ? '' : item.lifecycle === 'disabled' ? '（已停用）' : '（已归档）'}` }))}
        onChange={view.selectCluster} />
      <Input.Search aria-label="搜索总览集群" placeholder="搜索集群" allowClear
        defaultValue={view.search} onSearch={view.setSearch} disabled={view.busy} maxLength={100} />
      <Select aria-label="页面自动刷新" value={view.pollSeconds} onChange={view.setPollSeconds}
        options={[{ value: 0, label: '关闭页面刷新' }, { value: 30, label: '页面刷新 30 秒' }, { value: 60, label: '页面刷新 60 秒' }]} />
      {view.nextOffset < view.total ? <Button disabled={view.listLoading || view.busy}
        onClick={() => void view.loadClusters(true, view.nextOffset)}>加载更多集群</Button> : null}
    </div>
    {view.listError ? <Alert showIcon type="error" message={view.listError} action={
      <Button onClick={() => void view.loadClusters()}>重试</Button>} /> : null}
    {view.error ? <Alert showIcon type="error" message={view.error}
      action={<Button onClick={() => void view.retry()}>重新读取总览</Button>} /> : null}
    {view.notice ? <Alert showIcon type="info" message={view.notice} /> : null}
    {view.listLoading && !view.selectedId && !view.clusters.length ? <div className="k8s-loading"><Spin /><span>正在加载集群</span></div> : null}
    {!view.listLoading && !view.listError && !view.clusters.length
      ? <Empty description={view.search ? '暂无匹配集群' : '暂无已接入集群'}>
        <Button onClick={onOpenConnections}>接入集群</Button>
      </Empty> : null}
    {view.selectedId ? <>
      <div className="k8s-statusline">
        <strong>{cluster?.name ?? '集群'}</strong><span>{cluster?.version ?? '版本未知'}</span>
        <KubernetesCollectionTag state={state} />
        {disabled ? <Tag>{cluster.lifecycle === 'archived' ? '已归档' : '已停用'}</Tag> : null}
        {stale ? <Tag color="gold">数据已过期</Tag> : null}
        {data?.freshness === 'unavailable' ? <Tag color="red">数据不可用</Tag> : null}
        {view.loading ? <Spin size="small" /> : null}
      </div>
      {fallback && <Alert type="warning" showIcon
        message={`原生指标不可用（metrics.k8s.io）${nativeReason}。${fallback}。本次采集不完整，变更预检仍受限。`} />}
      <div className="k8s-statusline k8s-times">
        {state === 'failed' ? <span>失败时间 {date(data?.collection_finished_at)}</span> : null}
        <span>{state === 'failed' ? '清单快照时间' : '采集时间'} {date(data?.observed_at)}</span>
        <span>最近成功 {date(data?.last_success_at)}</span>
        <span>采集周期</span>
        <Select aria-label="集群采集周期" value={cluster?.collection_interval_seconds} placeholder="—"
          disabled={view.busy || !view.writable} onChange={view.setCollectionInterval}
          options={[{ value: 0, label: '手动采集' }, { value: 60, label: '60 秒' }, { value: 300, label: '5 分钟' }]} />
      </div>
      {resourceTab === 'summary' ? <>
      <div className="k8s-stats">
        {stats.map(({ key, title, resource, icon: Icon }) => <button className="k8s-stat" key={key}
          type="button" aria-label={`查看${title}资源清单`} onClick={() => openResources(resource)}>
          <span className="k8s-stat-label"><Icon size={17} /><span>{title}</span></span>
          <strong data-testid={`k8s-count-${key}`}>{counts?.[key] ?? '—'}</strong>
          <small>{resourceHint(data, resource)}</small>
        </button>)}
      </div>
      <div className="k8s-condition-row">
        <span>节点就绪 <strong>{counts?.nodes_ready ?? '—'}</strong></span>
        <span className={counts?.nodes_not_ready ? 'k8s-danger' : ''}>节点异常 <strong>{counts?.nodes_not_ready ?? '—'}</strong></span>
        <span className={counts?.pods_abnormal ? 'k8s-danger' : ''}>异常 Pod <strong>{counts?.pods_abnormal ?? '—'}</strong></span>
      </div>
      <section className="k8s-resources" aria-label="集群资源使用">
        <div className="k8s-section-heading"><h2>资源使用</h2>
          {metricStatus}
        </div>
        <div className="k8s-usage-grid">
          <Usage title="CPU 使用率" value={usage?.cpu_percent}
            detail={`${numeric(usage?.cpu_cores)} / ${numeric(fromPrometheus ? usage?.cpu_capacity_cores : usage?.cpu_allocatable_cores)} 核`} />
          <Usage title="内存使用率" value={usage?.memory_percent}
            detail={`${bytes(usage?.memory_bytes)} / ${bytes(fromPrometheus ? usage?.memory_capacity_bytes : usage?.memory_allocatable_bytes)}`} />
        </div>
        <div className="k8s-statusline k8s-times">
          <span>{fromPrometheus ? 'Prometheus / Node Exporter' : 'metrics.k8s.io'}</span>
          {fromPrometheus ? <span>节点总容量</span> : null}
          <Tooltip title={fromPrometheus ? 'CPU、内存和总容量按同一组节点汇总' : '参与用量和可分配资源汇总的同一组有效节点'}><span>
            {usage ? `${usage.covered_nodes} / ${usage.total_nodes ?? '—'}` : '—'} 个节点
          </span></Tooltip>
          <span>样本时间 {date(metrics?.sample_time)}</span><span>采样窗口 {metrics?.window ?? '—'}</span>
        </div>
      </section>
      {data?.errors.length ? <div className="k8s-error-list" aria-label="采集异常">
        {data.errors.map((item, index) => <Alert key={`${item.resource}-${index}`} type="warning" showIcon
          message={`${resourceLabels[item.resource] ?? '集群'}：${kubernetesFailureMessage(item.code, '本次读取未完成')}`} />)}
      </div> : null}
      <section className="k8s-events" aria-label="集群 Warning 事件">
        <div className="k8s-section-heading"><h2>Warning 事件</h2>
          <span>{counts?.warning_events ?? '—'} 个事件对象</span></div>
        <div className="table-frame"><Table dataSource={warnings} size="small" loading={view.loading && !data}
          rowKey={(item) => `${item.namespace}/${item.target}/${item.reason}/${item.last_seen}`}
          scroll={{ x: 650 }} pagination={false} columns={[
            { title: '原因', dataIndex: 'reason', width: 180 },
            { title: '对象', dataIndex: 'target', render: (value: string) => <span className="k8s-object">{value}</span> },
            { title: '命名空间', dataIndex: 'namespace', render: (value: string | null) => value ?? '—' },
            { title: '累计次数', dataIndex: 'count', render: (value: number | null) => value ?? '—' },
            { title: '最近发生', dataIndex: 'last_seen', render: date },
          ]} locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={
            data?.resources.events?.state === 'complete' ? '暂无 Warning 事件' : '尚无完整事件数据'
          } /> }} /></div>
      </section>
      </> : <section className="k8s-resource-browser" aria-label="集群资源清单"
        data-snapshot-id={resources.data?.run_id ?? undefined}>
        <div className="k8s-section-heading">
          <h2>资源清单</h2>
          {metricStatus}
        </div>
          <div className="k8s-resource-controls">
            <Select aria-label="资源类型" value={resourceKind} options={resourceKinds}
              onChange={(value: KubernetesResourceKind) => {
                setResourceKind(value); setResourceStatusFilter('');
              }} />
            <Input.Search aria-label="搜索资源" placeholder="搜索名称或 UID" allowClear
              value={resourceSearch} onChange={(event) => setResourceSearch(event.target.value)}
              maxLength={100} />
            <Input aria-label="命名空间筛选" placeholder="命名空间" allowClear
              value={resourceNamespace} onChange={(event) => setResourceNamespace(event.target.value)}
              maxLength={253} />
            <Select aria-label="资源状态" value={resourceStatusFilter || undefined} allowClear
              placeholder="状态筛选" onChange={(value) => setResourceStatusFilter(value)}
              options={[
                { value: 'Ready', label: 'Ready' }, { value: 'NotReady', label: 'NotReady' },
                { value: 'Running', label: 'Running' }, { value: 'Pending', label: 'Pending' },
                { value: 'Failed', label: 'Failed' }, { value: 'Active', label: 'Active' },
              ]} />
          </div>
          {resources.error ? <Alert showIcon type="error" message={resources.error}
            action={<Button onClick={() => void resources.retry()}>重新读取清单</Button>} /> : null}
          {resources.data ? <div className="k8s-statusline k8s-times">
            {resources.data.resource_state === 'complete' ? <Tag color="success">
              完整清单 · {resourceLabels[resourceKind]} {resources.data.resource_total} 个
            </Tag> : <Tag color={resources.data.resource_state === 'failed' ? 'error' : 'warning'}>{
              resources.data.resource_state === 'partial' ? '部分采集 · 总数未知'
                : resources.data.resource_state === 'failed' ? '读取失败 · 总数未知' : '未采集'
            }</Tag>}
            {!resources.data.browse_complete && resources.data.resource_state === 'complete'
              ? <Tag color="warning">清单仅展示部分资源</Tag> : null}
            <span>可浏览 {resources.data.available_count} 条</span>
            <span>采集时间 {date(resources.data.observed_at)}</span>
          </div> : null}
          <div className="table-frame">
            <Table<KubernetesResourceItem> dataSource={resources.items} loading={resources.loading}
              rowKey="uid" scroll={{ x: 760 }} pagination={false} columns={[
                { title: '名称', dataIndex: 'name', render: (value: string) =>
                  <span className="k8s-object">{value}</span> },
                { title: '命名空间', dataIndex: 'namespace', render: (value: string | null) => value ?? '—' },
                { title: '状态', render: (_, item) => resourceStatus(item) },
                { title: '重启次数', dataIndex: 'restarts', render: (value: number | undefined) => value ?? '—' },
                { title: '创建时间', dataIndex: 'created_at', render: date },
                { title: '操作', fixed: 'right', width: 92, render: (_, item) =>
                  <Button type="link" icon={<Eye size={15} />} onClick={() => resources.openDetail(item.uid)}>
                    查看
                  </Button> },
              ]} locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE}
                description={resources.loading ? '正在加载资源' : resources.data
                  ? resources.data.browse_complete ? '没有匹配的资源' : '当前快照没有可浏览的匹配条目'
                  : '暂无资源快照'} /> }} />
          </div>
          {resources.data && resources.data.available_count > resources.pageSize ? <Pagination
            className="k8s-resource-total" current={resources.page} pageSize={resources.pageSize}
            total={resources.data.available_count} showSizeChanger={false} onChange={resources.setPage} /> : null}
          <Drawer title={`${resourceKinds.find((item) => item.value === resourceKind)?.label ?? '资源'}详情`}
            open={resources.detailOpen} onClose={resources.clearDetail}
            loading={resources.detailLoading} width="min(520px, 100vw)">
            {resources.detailError ? <Alert showIcon type="error" message={resources.detailError}
              action={<Button onClick={() => void resources.detailRetry()}>重新读取详情</Button>} /> : null}
            {resources.detail?.item ? <div data-snapshot-id={resources.detail.run_id}>
              <ResourceDetailFields item={resources.detail.item} observedAt={resources.detail.observed_at}
                node={resourceKind === 'nodes'} />
            </div> : null}
          </Drawer>
      </section>}
    </> : null}
  </section>;
}
