import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { ConfigProvider } from 'antd';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { getKubernetesClusters, type KubernetesCluster } from '../api/kubernetes';
import {
  getKubernetesOverview, getKubernetesResource, getKubernetesResources,
  refreshKubernetesOverview, type KubernetesOverview, type KubernetesResourceDetail, type KubernetesResourceList,
} from '../api/kubernetesOverview';
import { KubernetesOverviewPage } from './KubernetesOverviewPage';

vi.mock('../api/kubernetes', async (original) => ({
  ...await original<typeof import('../api/kubernetes')>(),
  getKubernetesClusters: vi.fn(), updateKubernetesCluster: vi.fn(),
}));
vi.mock('../api/kubernetesOverview', async (original) => ({
  ...await original<typeof import('../api/kubernetesOverview')>(),
  getKubernetesOverview: vi.fn(), refreshKubernetesOverview: vi.fn(),
  getKubernetesResources: vi.fn(), getKubernetesResource: vi.fn(),
}));
const cluster = {
  id: 'cluster-one', name: '生产集群', lifecycle: 'active', revision: 1,
  collection_interval_seconds: 60, version: 'v1.31.2',
} as KubernetesCluster;
const completeResource = { state: 'complete', observed_count: 2, total: 2, error_code: null } as const;
const overview: KubernetesOverview = {
  cluster_id: cluster.id, collection_state: 'complete', freshness: 'fresh', run_id: 'run-one',
  snapshot_run_id: 'run-one',
  observed_at: '2026-11-17T01:00:00Z', last_success_at: '2026-11-17T01:00:00Z',
  counts: { nodes: 2, nodes_ready: 1, nodes_not_ready: 1, namespaces: 4, pods: 12, pods_abnormal: 2,
    deployments: 3, statefulsets: 1, daemonsets: 2, services: 7, warning_events: 1 },
  resources: Object.fromEntries(
    ['nodes', 'namespaces', 'pods', 'deployments', 'statefulsets', 'daemonsets', 'services', 'events']
      .map((kind) => [kind, completeResource]),
  ),
  metrics: { state: 'partial', cpu_cores: 0.25, cpu_allocatable_cores: 2, cpu_percent: 12.5,
    memory_bytes: 1073741824, memory_allocatable_bytes: 2147483648, memory_percent: 50,
    covered_nodes: 1, total_nodes: 2, sample_time: '2026-11-17T01:00:00Z', window: '30s',
    source: 'metrics.k8s.io', error_code: null },
  warnings: [{ reason: 'BackOff', target: 'Pod/api-123', namespace: 'production', count: 3, last_seen: '2026-11-17T01:00:00Z' }],
  errors: [],
};
const item = {
  kind: 'Node', uid: 'node-one', name: 'node-a', namespace: null,
  ready: false, kubelet_version: 'v1.31.2',
  addresses: [
    { type: 'InternalIP', address: '192.0.2.1' }, { type: 'InternalIP', address: '2001:db8::1' },
    { type: 'ExternalIP', address: '192.0.2.2' },
  ],
};
const resourceList: KubernetesResourceList = {
  cluster_id: cluster.id, kind: 'nodes', run_id: 'run-one', state: 'complete',
  observed_at: overview.observed_at, resource_state: 'complete', resource_total: 1,
  partial: false, browse_complete: true, available_count: 1, total: 1, items: [item],
};
const resourceDetail: KubernetesResourceDetail = {
  cluster_id: cluster.id, kind: 'nodes', run_id: 'run-one',
  state: 'complete', observed_at: overview.observed_at, item,
};
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((finish) => { resolve = finish; });
  return { promise, resolve };
}
function show(role: 'admin' | 'operator' | 'auditor' = 'admin') {
  return render(<ConfigProvider theme={{ token: { motion: false } }}>
    <KubernetesOverviewPage currentUser={{ role }} onOpenConnections={vi.fn()} />
  </ConfigProvider>);
}
beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(getKubernetesClusters).mockResolvedValue({ total: 1, items: [cluster] });
  vi.mocked(getKubernetesOverview).mockResolvedValue(overview);
  vi.mocked(refreshKubernetesOverview).mockResolvedValue({
    cluster_id: cluster.id, run_id: 'run-two', state: 'queued', merged: false,
  });
  vi.mocked(getKubernetesResources).mockResolvedValue(resourceList);
  vi.mocked(getKubernetesResource).mockResolvedValue(resourceDetail);
});
afterEach(() => vi.useRealTimers());

describe('KubernetesOverviewPage', () => {
  it('keeps the latest failure separate from an older snapshot and expires native usage', async () => {
    vi.mocked(getKubernetesOverview).mockResolvedValue({
      ...overview, collection_state: 'failed', freshness: 'stale', run_id: 'failed',
      collection_finished_at: '2026-11-24T12:21:00Z',
      metrics: { ...overview.metrics, state: 'complete' },
      errors: [{ resource: 'nodes', code: 'network_error', message: 'private-upstream' }],
    });
    show();
    expect(await screen.findByText('采集失败', {}, { timeout: 5000 })).toBeInTheDocument();
    expect(screen.getByText(/失败时间/)).not.toHaveTextContent('—');
    expect(screen.getByText(/节点：网络连接失败/)).toBeInTheDocument();
    expect(screen.getByText('指标已过期')).toBeInTheDocument();
    expect(screen.queryByText(/12\.5%|50\.0%|指标已采集|private-upstream/)).toBeNull();
    expect(screen.getByTestId('k8s-count-nodes')).toHaveTextContent('2');
  });

  it.each(['metrics.k8s.io', 'prometheus'] as const)('expires %s usage on the server deadline without polling', async (source) => {
    vi.useFakeTimers();
    vi.mocked(getKubernetesOverview).mockResolvedValue({
      ...overview, metrics: { ...overview.metrics, source, expires_at: new Date(Date.now() + 1_000).toISOString() },
    });
    await act(async () => { show(); });
    expect(screen.getByText('12.5%')).toBeInTheDocument();
    await act(async () => { vi.advanceTimersByTime(1_000); });
    expect(screen.getByText('指标已过期')).toBeInTheDocument();
    expect(screen.queryByText(/12\.5%|50\.0%/)).toBeNull();
    expect(getKubernetesOverview).toHaveBeenCalledTimes(1);
  });

  it('does not show live native usage when the selected cluster is disabled', async () => {
    vi.mocked(getKubernetesClusters).mockResolvedValue({ total: 1, items: [{ ...cluster, lifecycle: 'disabled' }] });
    show();
    await screen.findByText('已停用');
    await screen.findByText('采集完成');
    expect(screen.queryByText(/12\.5%|50\.0%|指标部分覆盖/)).toBeNull();
    expect(screen.getByLabelText('采集最新数据')).toBeDisabled();
  });

  it('restores the submitted read-only filter when reopening the overview', async () => {
    const first = show();
    const search = screen.getByRole('searchbox', { name: '搜索总览集群' });
    fireEvent.change(search, { target: { value: '生产' } });
    fireEvent.keyDown(search, { key: 'Enter', code: 'Enter' });
    await waitFor(() => expect(getKubernetesClusters).toHaveBeenLastCalledWith(
      expect.objectContaining({ search: '生产' }), expect.any(AbortSignal),
    ));
    first.unmount();
    show();
    expect(screen.getByRole('searchbox', { name: '搜索总览集群' })).toHaveValue('生产');
    expect(getKubernetesClusters).toHaveBeenLastCalledWith(expect.objectContaining({ search: '生产' }), expect.any(AbortSignal));
  });
  it.each(['operator', 'auditor'] as const)('does not query cluster data for %s', (role) => {
    show(role);
    expect(screen.getByText('当前阶段仅管理员可查看 Kubernetes 集群总览。')).toBeInTheDocument();
    expect(getKubernetesClusters).not.toHaveBeenCalled();
    expect(getKubernetesOverview).not.toHaveBeenCalled();
  });

  it('shows unknown values while the actual overview is loading', async () => {
    const pending = deferred<KubernetesOverview>();
    vi.mocked(getKubernetesOverview).mockReturnValue(pending.promise);
    show();
    await waitFor(() => expect(getKubernetesOverview).toHaveBeenCalled());
    expect(screen.getAllByText('—').length).toBeGreaterThan(5);
    expect(screen.queryByText('0%')).not.toBeInTheDocument();
    await act(async () => pending.resolve(overview));
    expect(await screen.findByText('12.5%')).toBeInTheDocument();
  });

  it('shows real counts, abnormal status, metric coverage and safe event fields', async () => {
    show();
    expect(await screen.findByText('12.5%')).toBeInTheDocument();
    expect(screen.getByText('50.0%')).toBeInTheDocument();
    expect(screen.getByText('1 / 2 个节点')).toBeInTheDocument();
    expect(screen.getByText('metrics.k8s.io')).toBeInTheDocument();
    expect(screen.getByText('BackOff')).toBeInTheDocument();
    expect(screen.getByText('Pod/api-123')).toBeInTheDocument();
    expect(screen.getByText('节点异常')).toBeInTheDocument();
    expect(refreshKubernetesOverview).not.toHaveBeenCalled();
  });

  it.each(['fresh', 'stale'] as const)('labels Prometheus node capacity and %s values', async (freshness) => {
    vi.mocked(getKubernetesOverview).mockResolvedValue({
      ...overview, freshness,
      metrics: { ...overview.metrics, source: 'prometheus', cpu_allocatable_cores: null,
        cpu_capacity_cores: 8, memory_allocatable_bytes: null, memory_capacity_bytes: 4294967296, window: '2m' },
    });
    show();
    expect(await screen.findByText('Prometheus / Node Exporter')).toBeInTheDocument();
    expect(screen.queryByText(/原生指标不可用/)).toBeNull();
    if (freshness === 'stale') {
      expect(screen.getByText('指标已过期')).toBeInTheDocument();
      expect(screen.queryByText('12.5%')).not.toBeInTheDocument();
    } else {
      expect(screen.getByText('节点总容量')).toBeInTheDocument();
      expect(screen.getByText('0.25 / 8.00 核')).toBeInTheDocument();
      expect(screen.getByText('1.00 GiB / 4.00 GiB')).toBeInTheDocument();
    }
  });

  it.each(['fresh', 'stale'] as const)('explains %s Prometheus fallback without clearing partial collection', async freshness => {
    vi.mocked(getKubernetesOverview).mockResolvedValue({
      ...overview, collection_state: 'partial', freshness,
      metrics: { ...overview.metrics, state: 'complete', source: 'prometheus', covered_nodes: 2 },
    });
    show();
    await screen.findByText('部分成功', {}, { timeout: 5000 });
    const notice = screen.getByText(/原生指标不可用/);
    expect(notice).toHaveTextContent('变更预检仍受限');
    if (freshness === 'fresh') {
      expect(notice).toHaveTextContent('Prometheus 覆盖 2 / 2 个节点');
      expect(screen.getByText('12.5%')).toBeInTheDocument();
    } else {
      expect(notice).toHaveTextContent('Prometheus 样本已过期');
      expect(screen.queryByText(/2 \/ 2 个节点|12\.5%/)).toBeNull();
    }
    expect(screen.queryByText('采集完成')).toBeNull();
    expect(refreshKubernetesOverview).not.toHaveBeenCalled();
  });

  it.each([
    ['api_unavailable', '集群所需 API 不可用'],
    ['private-response', '原因未确认'],
  ])('explains the native cause independently of the fallback: %s', async (native_error_code, reason) => {
    vi.mocked(getKubernetesOverview).mockResolvedValue({
      ...overview, collection_state: 'partial', freshness: 'fresh',
      metrics: { ...overview.metrics, state: 'unavailable', source: 'prometheus', native_error_code,
        error_code: 'prometheus_no_valid_samples', covered_nodes: 0, cpu_percent: null, memory_percent: null },
    });
    show();
    const notice = await screen.findByText(/原生指标不可用/);
    expect(notice).toHaveTextContent(reason);
    expect(notice).toHaveTextContent('Prometheus 指标也不可用');
    expect(notice).toHaveTextContent('变更预检仍受限');
    expect(screen.queryByText(/private-response/)).toBeNull();
  });

  it('keeps failed, partial and stale data distinct from healthy zero values', async () => {
    vi.mocked(getKubernetesOverview).mockResolvedValue({
      ...overview, collection_state: 'partial', freshness: 'stale',
      counts: { ...overview.counts, pods: null, pods_abnormal: null },
      resources: { ...overview.resources, pods: { state: 'partial', observed_count: 5, total: null, error_code: 'item_limit' } },
      metrics: { ...overview.metrics, state: 'unavailable', cpu_percent: null, memory_percent: null, covered_nodes: 0 },
      errors: [{ resource: 'pods', code: 'item_limit', message: 'unsafe-private-response' }],
    });
    show();
    expect(await screen.findByText('数据已过期')).toBeInTheDocument();
    expect(screen.getAllByText('部分成功').length).toBeGreaterThan(0);
    expect(screen.getByText('已观测 5 条 · 总数未知')).toBeInTheDocument();
    expect(screen.queryByText('0%')).not.toBeInTheDocument();
    expect(screen.queryByText('unsafe-private-response')).not.toBeInTheDocument();
    expect(screen.queryByText(/原生指标不可用/)).toBeNull();
  });

  it('binds results to the selected cluster and discards an old late response', async () => {
    const pending = deferred<KubernetesOverview>();
    vi.mocked(getKubernetesClusters).mockResolvedValue({
      total: 2, items: [cluster, { ...cluster, id: 'cluster-two', name: '研发集群' }],
    });
    vi.mocked(getKubernetesOverview).mockImplementation((id) =>
      id === cluster.id ? pending.promise : Promise.resolve({ ...overview, cluster_id: id, counts: { ...overview.counts, nodes: 8 } }));
    show();
    await waitFor(() => expect(getKubernetesOverview).toHaveBeenCalledWith(cluster.id, expect.any(AbortSignal)));
    fireEvent.mouseDown(screen.getByRole('combobox', { name: '选择 Kubernetes 集群' }));
    fireEvent.click(await screen.findByText('研发集群', { selector: '.ant-select-item-option-content' }));
    await waitFor(() => expect(getKubernetesOverview).toHaveBeenCalledWith('cluster-two', expect.any(AbortSignal)));
    await act(async () => pending.resolve(overview));
    expect(screen.getByTestId('k8s-count-nodes')).toHaveTextContent('8');
    expect(screen.queryByText('正在加载')).not.toBeInTheDocument();
  });

  it('queues a refresh once despite repeated clicks and follows the same cluster', async () => {
    const pending = deferred<Awaited<ReturnType<typeof refreshKubernetesOverview>>>();
    vi.mocked(refreshKubernetesOverview).mockReturnValue(pending.promise);
    show(); await screen.findByText('12.5%');
    const refresh = screen.getByRole('button', { name: '采集最新数据' });
    fireEvent.click(refresh); fireEvent.click(refresh);
    expect(refreshKubernetesOverview).toHaveBeenCalledTimes(1);
    expect(refreshKubernetesOverview).toHaveBeenCalledWith(cluster.id, expect.any(AbortSignal));
    await act(async () => pending.resolve({
      cluster_id: cluster.id, run_id: 'run-two', state: 'queued', merged: true,
    }));
    await waitFor(() => expect(refresh).toBeEnabled());
  });

  it('does not show a fake empty fleet when loading fails', async () => {
    vi.mocked(getKubernetesClusters).mockRejectedValue(new Error('private details'));
    show();
    expect(await screen.findByRole('alert')).toHaveTextContent('集群请求失败');
    expect(screen.queryByText('暂无已接入集群')).not.toBeInTheDocument();
  });

  it('clears the selected overview when a search returns no matching clusters', async () => {
    vi.mocked(getKubernetesClusters).mockImplementation(async (params) =>
      params?.search ? { total: 0, items: [] } : { total: 1, items: [cluster] });
    show();
    await screen.findByText('12.5%');
    const search = screen.getByRole('searchbox', { name: '搜索总览集群' });
    fireEvent.change(search, { target: { value: '不存在的集群' } });
    fireEvent.keyDown(search, { key: 'Enter', code: 'Enter' });
    expect(await screen.findByText('暂无匹配集群')).toBeInTheDocument();
    expect(screen.queryByText('12.5%')).not.toBeInTheDocument();
  });

  it('aborts an overview read on unmount and does not show it after permission loss', async () => {
    const pending = deferred<KubernetesOverview>();
    vi.mocked(getKubernetesOverview).mockReturnValue(pending.promise);
    const rendered = show();
    await waitFor(() => expect(getKubernetesOverview).toHaveBeenCalled());
    const signal = vi.mocked(getKubernetesOverview).mock.calls[0][1];
    rendered.rerender(<KubernetesOverviewPage currentUser={{ role: 'auditor' }} onOpenConnections={vi.fn()} />);
    expect(signal?.aborted).toBe(true);
    await act(async () => pending.resolve(overview));
    expect(screen.queryByText('12.5%')).not.toBeInTheDocument();
    expect(screen.getByText('当前阶段仅管理员可查看 Kubernetes 集群总览。')).toBeInTheDocument();
  });

  it('loads a selected resource kind and opens its read-only detail', async () => {
    show();
    await screen.findByText('12.5%');
    fireEvent.click(screen.getByRole('button', { name: '查看节点资源清单' }));
    expect(await screen.findByText('node-a')).toBeInTheDocument();
    expect(getKubernetesResources).toHaveBeenCalledWith(
      cluster.id, 'nodes', { search: '', namespace: '', status: '', offset: 0, limit: 50, snapshot_run_id: 'run-one' },
      expect.any(AbortSignal),
    );
    fireEvent.click(screen.getByRole('button', { name: '查看' }));
    expect(await screen.findByText('Node详情')).toBeInTheDocument();
    expect(getKubernetesResource).toHaveBeenCalledWith(
      cluster.id, 'nodes', 'node-one', 'run-one', expect.any(AbortSignal),
    );
    const dialog = within(screen.getByRole('dialog'));
    expect(await dialog.findByText('未就绪')).toBeInTheDocument();
    expect(dialog.getByText('192.0.2.1、2001:db8::1')).toBeVisible();
    expect(dialog.getByText('v1.31.2')).toBeVisible();
    expect(dialog.getByText('技术字段').parentElement).not.toHaveAttribute('open');
    fireEvent.click(dialog.getByRole('button', { name: 'Close' }));
    fireEvent.click(screen.getByRole('button', { name: '返回总览' }));
    expect(screen.getByText('生产集群', { selector: 'strong' })).toBeInTheDocument();
  });

  it('shows partial resource snapshots without presenting a fake total', async () => {
    vi.mocked(getKubernetesResources).mockResolvedValue({
      ...resourceList, state: 'partial', resource_state: 'partial', resource_total: null,
      partial: true, browse_complete: false, total: null,
    });
    show();
    await screen.findByText('12.5%');
    fireEvent.click(screen.getByRole('button', { name: '资源清单' }));
    expect(await screen.findByText('部分采集 · 总数未知')).toBeInTheDocument();
    expect(screen.getByText('可浏览 1 条')).toBeInTheDocument();
    expect(screen.queryByText('共 0 条')).not.toBeInTheDocument();
  });

  it('shows a complete Node inventory when metrics fail and a newer attempt is queued', async () => {
    vi.mocked(getKubernetesOverview).mockResolvedValue({
      ...overview, run_id: 'queued-attempt', collection_state: 'queued',
      counts: { ...overview.counts, nodes: 1 },
      resources: { ...overview.resources, nodes: { ...completeResource, observed_count: 1, total: 1 } },
      metrics: { ...overview.metrics, state: 'unavailable', cpu_percent: null, memory_percent: null },
    });
    vi.mocked(getKubernetesResources).mockResolvedValue({ ...resourceList, state: 'partial' });
    show();
    expect(await screen.findByText('指标不可用')).toBeInTheDocument();
    await waitFor(() => expect(screen.getByTestId('k8s-count-nodes')).toHaveTextContent('1'));
    expect(screen.getByTestId('k8s-count-nodes').parentElement).toHaveTextContent('完整清单');
    fireEvent.click(screen.getByRole('button', { name: '资源清单' }));
    expect(await screen.findByText('完整清单 · 节点 1 个')).toBeInTheDocument();
    expect(within(screen.getByRole('region', { name: '集群资源清单' })).getByText('指标不可用')).toBeInTheDocument();
    expect(screen.queryByText('部分采集 · 总数未知')).not.toBeInTheDocument();
    expect(getKubernetesResources).toHaveBeenCalledWith(
      cluster.id, 'nodes', expect.objectContaining({ snapshot_run_id: 'run-one' }), expect.any(AbortSignal),
    );
  });

  it('keeps a known total distinct from a truncated browser and pins each page', async () => {
    vi.mocked(getKubernetesResources).mockResolvedValue({
      ...resourceList, resource_total: 1200, partial: true, browse_complete: false,
      available_count: 75, total: null,
    });
    show();
    await screen.findByText('12.5%');
    fireEvent.click(screen.getByRole('button', { name: '资源清单' }));
    expect(await screen.findByText('完整清单 · 节点 1200 个')).toBeInTheDocument();
    expect(screen.getByText('清单仅展示部分资源')).toBeInTheDocument();
    expect(screen.getByText('可浏览 75 条')).toBeInTheDocument();
    const page = document.querySelector('.ant-pagination-item-2 button, .ant-pagination-item-2 a');
    if (!page) throw new Error('Expected a second page of available resources');
    fireEvent.click(page);
    await waitFor(() => expect(getKubernetesResources).toHaveBeenLastCalledWith(
      cluster.id, 'nodes', expect.objectContaining({ offset: 50, snapshot_run_id: 'run-one' }), expect.any(AbortSignal),
    ));
  });

  it('updates an open detail with its list and clears it when the cluster changes', async () => {
    const second = { ...cluster, id: 'cluster-two', name: '研发集群' };
    const pendingOldDetail = deferred<KubernetesResourceDetail>();
    vi.mocked(getKubernetesClusters).mockResolvedValue({ total: 2, items: [cluster, second] });
    vi.mocked(getKubernetesOverview).mockResolvedValueOnce(overview).mockResolvedValueOnce({
      ...overview, run_id: 'run-two', snapshot_run_id: 'run-two',
    }).mockResolvedValueOnce({ ...overview, cluster_id: second.id, snapshot_run_id: 'second-run' });
    vi.mocked(getKubernetesResources).mockImplementation(async (id, kind, params) => ({
      ...resourceList, cluster_id: id, kind, run_id: params?.snapshot_run_id ?? null,
      items: [{ ...item, name: id === second.id ? 'node-b' : 'node-a' }],
    }));
    vi.mocked(getKubernetesResource).mockImplementation((_, __, ___, run) =>
      run === 'run-one' ? pendingOldDetail.promise : Promise.resolve({
        ...resourceDetail, run_id: run, item: { ...item, kubelet_version: 'v1.32.0' },
      }));
    show();
    await screen.findByText('12.5%');
    fireEvent.click(screen.getByRole('button', { name: '资源清单' }));
    expect(await screen.findByText('node-a')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '查看' }));
    expect(await screen.findByRole('dialog')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '采集最新数据' }));
    expect(await within(screen.getByRole('dialog')).findByText('v1.32.0')).toBeInTheDocument();
    expect(getKubernetesResources).toHaveBeenLastCalledWith(
      cluster.id, 'nodes', expect.objectContaining({ snapshot_run_id: 'run-two' }), expect.any(AbortSignal),
    );
    await act(async () => pendingOldDetail.resolve(resourceDetail));
    expect(within(screen.getByRole('dialog')).queryByText('v1.31.2')).not.toBeInTheDocument();
    fireEvent.mouseDown(screen.getByRole('combobox', { name: '选择 Kubernetes 集群' }));
    fireEvent.click(await screen.findByText('研发集群', { selector: '.ant-select-item-option-content' }));
    expect(await screen.findByText('node-b')).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(getKubernetesResources).toHaveBeenLastCalledWith(
      second.id, 'nodes', expect.objectContaining({ snapshot_run_id: 'second-run' }), expect.any(AbortSignal),
    );
  });

});
