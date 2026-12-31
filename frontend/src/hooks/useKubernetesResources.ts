import { useEffect, useState } from 'react';
import { getKubernetesResource, getKubernetesResources, type KubernetesResourceKind } from '../api/kubernetesOverview';
import { kubernetesRequestError } from '../api/kubernetes';
import { usePagedResource } from './usePagedResource';
import { useResource } from './useResource';
import { keyOf } from './resourceStore';

const PAGE_SIZE = 50;
const mismatchedSnapshot = '资源与当前快照不一致，请重新加载总览';
const displayError = (err: Error | null) => err
  ? err.message === mismatchedSnapshot ? mismatchedSnapshot : kubernetesRequestError(err) : undefined;

export function useKubernetesResources(
  clusterId: string | undefined,
  snapshotRunId: string | null | undefined,
  kind: KubernetesResourceKind,
  filters: { namespace?: string; search?: string; status?: string },
  enabled: boolean,
) {
  const { namespace, search, status } = filters;
  const ready = Boolean(enabled && clusterId && snapshotRunId);
  const scope = ready ? keyOf([clusterId, kind, namespace, search, status]) : '';
  const [selection, setSelection] = useState<{ scope: string; uid: string }>();
  const uid = scope && selection?.scope === scope ? selection.uid : undefined;
  useEffect(() => { setSelection(old => old?.scope === scope ? old : undefined); }, [scope]);

  const list = usePagedResource(['kubernetes', 'inventory', scope, snapshotRunId], async (page, signal) => {
    if (!clusterId || !snapshotRunId) throw new Error(mismatchedSnapshot);
    const result = await getKubernetesResources(clusterId, kind, {
      search, namespace, status, snapshot_run_id: snapshotRunId, offset: (page - 1) * PAGE_SIZE, limit: PAGE_SIZE,
    }, signal);
    if (result.cluster_id !== clusterId || result.kind !== kind || result.run_id !== snapshotRunId) {
      throw new Error(mismatchedSnapshot);
    }
    return result;
  }, { enabled: ready, volatile: false, staleMs: 15_000, maxAgeMs: 60_000,
    pageStateKey: ready ? `kubernetes:inventory:${clusterId}:${kind}` : null });

  const detail = useResource(['kubernetes', 'inventory-detail', scope, snapshotRunId, uid], async signal => {
    if (!clusterId || !snapshotRunId || !uid) throw new Error(mismatchedSnapshot);
    const result = await getKubernetesResource(clusterId, kind, uid, snapshotRunId, signal);
    if (result.cluster_id !== clusterId || result.kind !== kind || result.run_id !== snapshotRunId
      || result.item.uid !== uid) throw new Error(mismatchedSnapshot);
    return result;
  }, { enabled: Boolean(uid), volatile: true, staleMs: 0, maxAgeMs: 30_000 });

  return {
    data: list.data, items: list.data?.items ?? [], loading: list.loading, page: list.page,
    pageSize: PAGE_SIZE, setPage: list.setPage, retry: list.refresh, detailRetry: detail.refresh,
    detail: detail.data, detailOpen: Boolean(uid), detailLoading: detail.loading,
    error: displayError(list.error), detailError: displayError(detail.error),
    openDetail: (id: string) => setSelection({ scope, uid: id }),
    clearDetail: () => setSelection(undefined),
  };
}
