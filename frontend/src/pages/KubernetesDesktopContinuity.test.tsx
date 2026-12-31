import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../api/client';
import { getKubernetesClusters, type KubernetesCluster } from '../api/kubernetes';
import {
  decideHelmApproval, getHelmApprovals, getHelmCharts, getKubernetesChangeCapabilities, type HelmApproval,
} from '../api/kubernetesChanges';
import { resetResources } from '../hooks/resourceStore';
import { KubernetesChangesPage } from './KubernetesChangesPage';
import { KubernetesClustersPage } from './KubernetesClustersPage';

vi.mock('../api/kubernetes', async original => ({
  ...await original<typeof import('../api/kubernetes')>(), getKubernetesClusters: vi.fn(),
}));
vi.mock('../api/kubernetesChanges', () => ({
  getHelmCharts: vi.fn(), getKubernetesChangeCapabilities: vi.fn(), getHelmApprovals: vi.fn(), decideHelmApproval: vi.fn(),
}));

const cluster = { id: 'qa', name: '管理集群', revision: 5, lifecycle: 'active', endpoint: 'https://example.test',
  authorization_status: 'verified', connection_status: 'connected', collection_interval_seconds: 60 } as KubernetesCluster;
const request: HelmApproval = {
  id: 'qa-approval', status: 'pending', cluster_revision: 5, requested_by: 'operator', reviewed_by: null,
  namespace: 'sales', release_name: 'portal', resources: [], reason: '升级测试',
  chart: { id: 'demo', name: 'Demo', version: '1.0.0', digest: `sha256:${'a'.repeat(64)}` },
  submitted_at: '2026-12-30T12:00:00Z', reviewed_at: null, expires_at: '2030-01-01T00:00:00Z',
  execution_available: false, can_review: true,
};
const button = (name: string) => screen.getByRole('button', { name });

describe('电脑端集群管理连续操作', () => {
  beforeEach(() => {
    vi.resetAllMocks();
    vi.mocked(getKubernetesClusters).mockResolvedValue({ items: [cluster], total: 1 });
    vi.mocked(getHelmCharts).mockResolvedValue({ enabled: false, charts: [] });
    vi.mocked(getKubernetesChangeCapabilities).mockResolvedValue({
      cluster_id: cluster.id, cluster_revision: 5, actions: [], snapshot_freshness: 'fresh',
      observed_at: '2026-12-31T08:00:00Z', node_count: 1, ready_nodes: 1,
    });
    vi.mocked(getHelmApprovals).mockResolvedValue({ items: [request], total: 1 });
  });

  async function expand() {
    render(<KubernetesChangesPage initialCluster={cluster} initialAction="helm" />);
    fireEvent.click(await screen.findByRole('button', { name: '查看审批：portal' }));
    const opinion = screen.getByRole('textbox', { name: '确认意见' });
    fireEvent.change(opinion, { target: { value: 'no' } });
    expect(opinion).toHaveValue('no');
    return opinion;
  }

  it('刷新同一集群时保留展开和输入；加载期间不能提交，刷新也不会自动提交', async () => {
    const input = await expand();
    let finish!: () => void;
    vi.mocked(getHelmApprovals).mockImplementationOnce(() => new Promise(resolve => {
      finish = () => resolve({ items: [request], total: 1 });
    }));
    fireEvent.click(button('刷新集群'));
    await waitFor(() => expect(getHelmApprovals).toHaveBeenCalledTimes(2));
    expect(input).toBeInTheDocument();
    expect(input).toHaveValue('no');
    expect(button('确认')).toBeDisabled();
    await act(async () => finish());
    await waitFor(() => expect(button('确认')).toBeEnabled());
    expect(input).toHaveValue('no');
    expect(decideHelmApproval).not.toHaveBeenCalled();
  });

  it('刷新失败保留同一条记录但冻结操作，撤权彻底清空', async () => {
    const input = await expand();
    vi.mocked(getHelmApprovals).mockRejectedValueOnce(new ApiError('暂时不可用', 503));
    fireEvent.click(button('刷新审批记录'));
    await screen.findByText(/审批记录刷新失败/);
    expect(input).toHaveValue('no');
    expect(button('确认')).toBeDisabled();
    vi.mocked(getHelmApprovals).mockRejectedValueOnce(new ApiError('无权限', 403));
    fireEvent.click(screen.getByRole('button', { name: /重\s*试/ }));
    await waitFor(() => expect(screen.queryByText(/portal/)).toBeNull());
    expect(input).not.toBeInTheDocument();
    expect(decideHelmApproval).not.toHaveBeenCalled();
  });

  it('返回集群接入立即恢复已提交的筛选，重新登录后不保留', async () => {
    const view = () => render(<KubernetesClustersPage currentUser={{ role: 'admin' }} />);
    const search = () => screen.getByRole('searchbox', { name: '搜索 Kubernetes 集群' });
    const first = view();
    await screen.findByText(cluster.name);
    fireEvent.change(search(), { target: { value: '管理' } });
    fireEvent.keyDown(search(), { key: 'Enter', code: 'Enter', keyCode: 13 });
    await waitFor(() => expect(getKubernetesClusters).toHaveBeenLastCalledWith(
      expect.objectContaining({ search: '管理' }), expect.any(AbortSignal)));
    await screen.findByText(cluster.name);
    first.unmount();
    await act(async () => {});
    vi.mocked(getKubernetesClusters).mockImplementation(() => new Promise(() => {}));
    const second = view();
    expect(search()).toHaveValue('管理');
    expect(screen.getByText(cluster.name)).toBeVisible();
    second.unmount();
    resetResources();
    view();
    expect(search()).toHaveValue('');
    expect(screen.queryByText(cluster.name)).toBeNull();
  });
});
