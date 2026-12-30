import { act, fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { getKubernetesClusters, type KubernetesCluster } from '../api/kubernetes';
import { KubernetesManagementPage } from './KubernetesManagementPage';
import { readResource } from '../hooks/resourceStore';

vi.mock('../api/kubernetes', async (original) => ({
  ...await original<typeof import('../api/kubernetes')>(), getKubernetesClusters: vi.fn(),
}));
vi.mock('./KubernetesClustersPage', () => ({
  KubernetesClustersPage: ({ onOpenOverview }: { onOpenOverview: (cluster: { id: string; name: string }) => void }) =>
    <button onClick={() => onOpenOverview({ id: 'cluster-15', name: 'K8s 15' })}>打开已选集群总览</button>,
}));
vi.mock('./KubernetesOverviewPage', () => ({
  KubernetesOverviewPage: ({ initialCluster, onOpenConnections }: {
    initialCluster?: { id: string }; onOpenConnections: () => void;
  }) => <><p>总览目标 {initialCluster?.id ?? '未选择'}</p><button onClick={onOpenConnections}>返回接入</button></>,
}));
const getClusters = vi.mocked(getKubernetesClusters);
const active = { id: 'active-1', lifecycle: 'active' } as KubernetesCluster;
beforeEach(() => { getClusters.mockReset().mockResolvedValue({ items: [], total: 0 }); });
describe('Kubernetes management tabs', () => {
  it('shows the changes tab only for administrators', () => {
    const view = render(<KubernetesManagementPage currentUser={{ role: 'auditor' }} />);
    expect(screen.queryByRole('tab', { name: '变更预检' })).not.toBeInTheDocument();
    expect(screen.queryByRole('tab', { name: '变更工单' })).not.toBeInTheDocument();
    expect(getClusters).not.toHaveBeenCalled();
    view.rerender(<KubernetesManagementPage currentUser={{ role: 'admin' }} />);
    expect(screen.getByRole('tab', { name: '变更预检' })).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: '变更工单' })).toBeInTheDocument();
  });
  it('defaults to cluster overview for an enabled cluster and queries only active clusters', async () => {
    getClusters.mockResolvedValue({ items: [active], total: 1 });
    render(<KubernetesManagementPage currentUser={{ role: 'admin' }} />);
    expect(await screen.findByText('总览目标 active-1')).toBeInTheDocument();
    expect(getClusters).toHaveBeenCalledWith({ status: 'active', limit: 1 }, expect.any(AbortSignal));
  });
  it('reuses only the default cluster identifier and restores a manual tab immediately', async () => {
    getClusters.mockResolvedValue({ items: [{ ...active, name: '配置名称' }], total: 1 });
    const first = render(<KubernetesManagementPage currentUser={{ role: 'admin' }} />);
    await screen.findByText('总览目标 active-1');
    first.unmount();
    expect(readResource(['kubernetes', 'landing'])).toEqual({ id: active.id });
    const second = render(<KubernetesManagementPage currentUser={{ role: 'admin' }} />);
    expect(screen.getByText('总览目标 active-1')).toBeVisible();
    fireEvent.click(screen.getByRole('tab', { name: '集群接入' }));
    second.unmount();
    render(<KubernetesManagementPage currentUser={{ role: 'admin' }} />);
    expect(screen.getByRole('tab', { name: '集群接入' })).toHaveAttribute('aria-selected', 'true');
    expect(getClusters).toHaveBeenCalledTimes(1);
  });
  it('opens connections for an empty list and passes the manually selected cluster into overview', async () => {
    render(<KubernetesManagementPage currentUser={{ role: 'admin' }} />);
    await screen.findByRole('button', { name: '打开已选集群总览' });
    expect(screen.getByRole('tab', { name: '集群接入' })).toHaveAttribute('aria-selected', 'true');
    fireEvent.click(screen.getByRole('button', { name: '打开已选集群总览' }));
    expect(screen.getByText('总览目标 cluster-15')).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: '集群总览' })).toHaveAttribute('aria-selected', 'true');
    fireEvent.click(screen.getByRole('button', { name: '返回接入' }));
    expect(screen.getByRole('button', { name: '打开已选集群总览' })).toBeInTheDocument();
  });
  it('shows an error with retry and recovers the default tab', async () => {
    getClusters.mockRejectedValueOnce(new Error('internal error')).mockResolvedValueOnce({ items: [active], total: 1 });
    render(<KubernetesManagementPage currentUser={{ role: 'admin' }} />);
    expect(await screen.findByRole('alert')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /重\s*试/ }));
    expect(await screen.findByText('总览目标 active-1')).toBeInTheDocument();
  });
  it('does not override a manually selected tab while the list is loading', async () => {
    let resolve!: (result: { items: KubernetesCluster[]; total: number }) => void;
    getClusters.mockImplementationOnce(() => new Promise((finish) => { resolve = finish; }));
    render(<KubernetesManagementPage currentUser={{ role: 'admin' }} />);
    fireEvent.click(screen.getByRole('tab', { name: '集群接入' }));
    await act(async () => resolve({ items: [active], total: 1 }));
    expect(screen.getByRole('tab', { name: '集群接入' })).toHaveAttribute('aria-selected', 'true');
    expect(screen.queryByText('总览目标 active-1')).not.toBeInTheDocument();
  });
});
