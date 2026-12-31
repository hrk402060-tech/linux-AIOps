import { act, renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { getKubernetesClusters, type KubernetesCluster } from '../api/kubernetes';
import {
  getKubernetesOverview, getKubernetesResource, getKubernetesResources,
  type KubernetesOverview, type KubernetesResourceList,
} from '../api/kubernetesOverview';
import { useKubernetesOverview } from '../hooks/useKubernetesOverview';
import { useKubernetesResources } from '../hooks/useKubernetesResources';

vi.mock('../api/kubernetes', async (original) => ({
  ...await original<typeof import('../api/kubernetes')>(), getKubernetesClusters: vi.fn(),
}));
vi.mock('../api/kubernetesOverview', async (original) => ({
  ...await original<typeof import('../api/kubernetesOverview')>(),
  getKubernetesOverview: vi.fn(), getKubernetesResource: vi.fn(), getKubernetesResources: vi.fn(),
}));

const clusters = ['first', 'second'].map(id => ({ id, name: id, lifecycle: 'active', revision: 1 } as KubernetesCluster));
const item = { name: 'one', uid: 'uid-one', namespace: null, kind: 'Node' };
const listed: KubernetesResourceList = {
  items: [item], cluster_id: 'first', run_id: 'snap', kind: 'nodes', state: 'complete', observed_at: null,
  resource_state: 'complete', browse_complete: true, partial: false, resource_total: 51, available_count: 51, total: 51,
};
const summary = (id: string) => ({ cluster_id: id, snapshot_run_id: id, collection_state: 'complete' } as KubernetesOverview);
const resources = () => useKubernetesResources('first', 'snap', 'nodes', {}, true);
beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(getKubernetesClusters).mockResolvedValue({ total: 2, items: clusters });
  vi.mocked(getKubernetesOverview).mockImplementation(async id => summary(id));
  vi.mocked(getKubernetesResources).mockResolvedValue(listed);
  vi.mocked(getKubernetesResource).mockResolvedValue({
    cluster_id: 'first', run_id: 'snap', kind: 'nodes', state: 'complete', observed_at: null, item,
  });
});

it('从接入页显式进入后，返回总览仍停留在用户最后选择的集群', async () => {
  const a = renderHook(() => useKubernetesOverview(true, clusters[0]));
  await waitFor(() => expect(a.result.current.data?.cluster_id).toBe('first'));
  act(() => a.result.current.selectCluster('second'));
  await waitFor(() => expect(a.result.current.data?.cluster_id).toBe('second'));
  a.unmount();
  const b = renderHook(() => useKubernetesOverview(true, { id: 'first' }));
  expect(b.result.current.selectedId).toBe('second');
  expect(b.result.current.data?.cluster_id).toBe('second');
});

describe('cluster read continuity', () => {
  it('shows the last chosen overview immediately while a new visit is being confirmed', async () => {
    const a = renderHook(() => useKubernetesOverview(true, { id: 'first' }));
    await waitFor(() => expect(a.result.current.data?.cluster_id).toBe('first'));
    act(() => a.result.current.selectCluster('second'));
    await waitFor(() => expect(a.result.current.data?.cluster_id).toBe('second'));
    a.unmount();
    vi.mocked(getKubernetesClusters).mockReturnValue(new Promise(() => undefined));
    vi.mocked(getKubernetesOverview).mockReturnValue(new Promise(() => undefined));
    const b = renderHook(() => useKubernetesOverview(true, { id: 'first' }));
    expect(b.result.current.selectedId).toBe('second');
    expect(b.result.current.data?.cluster_id).toBe('second');
    expect(b.result.current.writable).toBe(false);
  });

  it('retains the previous page while the next page is pending, then restores that page on return', async () => {
    const a = renderHook(resources);
    await waitFor(() => expect(a.result.current.items).toEqual([item]));
    let finish!: (value: KubernetesResourceList) => void;
    vi.mocked(getKubernetesResources).mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    act(() => a.result.current.setPage(2));
    expect(a.result.current.items).toEqual([item]);
    expect(a.result.current.page).toBe(1);
    const next = { ...item, uid: 'two', name: 'two' };
    await act(async () => finish({ ...listed, items: [next] }));
    expect(a.result.current.items).toEqual([next]);
    a.unmount();
    const b = renderHook(resources);
    expect(b.result.current.page).toBe(2);
    expect(b.result.current.items).toEqual([next]);
    expect(getKubernetesResources).toHaveBeenCalledTimes(2);
  });

  it('shares one request for a snapshot but never reopens a cached detail', async () => {
    const a = renderHook(resources);
    const b = renderHook(resources);
    await waitFor(() => expect(b.result.current.data).toBeDefined());
    expect(getKubernetesResources).toHaveBeenCalledTimes(1);
    act(() => a.result.current.openDetail(item.uid));
    await waitFor(() => expect(a.result.current.detail?.item.uid).toBe(item.uid));
    await act(async () => a.result.current.clearDetail());
    vi.mocked(getKubernetesResource).mockReturnValueOnce(new Promise(() => undefined));
    act(() => a.result.current.openDetail(item.uid));
    expect(a.result.current.detail).toBeUndefined();
    expect(getKubernetesResource).toHaveBeenCalledTimes(2);
  });
});
