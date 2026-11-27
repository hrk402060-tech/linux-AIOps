import { useEffect, useState } from 'react';
import {
  getKubernetesResource, getKubernetesResources,
  type KubernetesResourceDetail, type KubernetesResourceItem, type KubernetesResourceKind,
  type KubernetesResourceList,
} from '../api/kubernetesOverview';
import { kubernetesRequestError } from '../api/kubernetes';

type Result<T> = { key: string; data?: T; error?: string };
const PAGE_SIZE = 50;
const mismatchedSnapshot = '资源与当前快照不一致，请重新加载总览';

export function useKubernetesResources(
  clusterId: string | undefined,
  snapshotRunId: string | null | undefined,
  kind: KubernetesResourceKind,
  filters: { namespace?: string; search?: string; status?: string },
  enabled: boolean,
) {
  const { namespace, search, status } = filters;
  const scope = enabled && clusterId ? JSON.stringify([clusterId, kind]) : '';
  const query = JSON.stringify([scope, snapshotRunId, namespace, search, status]);
  const [pagination, setPagination] = useState({ query, page: 1 });
  const page = pagination.query === query ? pagination.page : 1;
  const listKey = JSON.stringify([query, page]);
  const [listResult, setListResult] = useState<Result<KubernetesResourceList>>();
  const [selection, setSelection] = useState<{ scope: string; uid: string }>();
  const detailUid = scope && selection?.scope === scope ? selection.uid : undefined;
  const detailKey = JSON.stringify([scope, snapshotRunId, detailUid]);
  const [detailResult, setDetailResult] = useState<Result<KubernetesResourceDetail>>();
  const ready = Boolean(scope && snapshotRunId);

  useEffect(() => {
    setSelection((previous) => previous?.scope === scope ? previous : undefined);
  }, [scope]);

  useEffect(() => {
    if (!ready || !clusterId || !snapshotRunId) return;
    const controller = new AbortController();
    setListResult(undefined);
    void getKubernetesResources(clusterId, kind, {
      search, namespace, status, snapshot_run_id: snapshotRunId, offset: (page - 1) * PAGE_SIZE, limit: PAGE_SIZE,
    }, controller.signal)
      .then((data) => {
        if (controller.signal.aborted) return;
        setListResult(data.cluster_id === clusterId && data.kind === kind && data.run_id === snapshotRunId
          ? { key: listKey, data } : { key: listKey, error: mismatchedSnapshot });
      })
      .catch((failure: unknown) => {
        if (!controller.signal.aborted) setListResult({ key: listKey, error: kubernetesRequestError(failure) });
      });
    return () => controller.abort();
  }, [ready, clusterId, snapshotRunId, kind, namespace, search, status, listKey, page]);

  useEffect(() => {
    if (!ready || !clusterId || !snapshotRunId || !detailUid) return;
    const controller = new AbortController();
    setDetailResult(undefined);
    void getKubernetesResource(clusterId, kind, detailUid, snapshotRunId, controller.signal)
      .then((data) => {
        if (controller.signal.aborted) return;
        const matches = data.cluster_id === clusterId && data.kind === kind
          && data.run_id === snapshotRunId && data.item.uid === detailUid;
        setDetailResult(matches ? { key: detailKey, data } : { key: detailKey, error: mismatchedSnapshot });
      })
      .catch((failure: unknown) => {
        if (!controller.signal.aborted) {
          setDetailResult({ key: detailKey, error: kubernetesRequestError(failure) });
        }
      });
    return () => controller.abort();
  }, [ready, clusterId, snapshotRunId, kind, detailUid, detailKey]);

  const list = ready && listResult?.key === listKey ? listResult : undefined;
  const detailOpen = Boolean(ready && detailUid);
  const selected = detailOpen && detailResult?.key === detailKey ? detailResult : undefined;
  return {
    data: list?.data, items: list?.data?.items ?? ([] as KubernetesResourceItem[]), loading: ready && !list,
    page, pageSize: PAGE_SIZE, setPage: (next: number) => setPagination({ query, page: next }),
    detail: selected?.data, detailOpen, detailLoading: detailOpen && !selected,
    error: list?.error, detailError: selected?.error,
    openDetail: (uid: string) => setSelection({ scope, uid }),
    clearDetail: () => setSelection(undefined),
  };
}
