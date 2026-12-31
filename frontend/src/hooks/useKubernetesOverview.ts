import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { ApiError } from '../api/client';
import { usePageState, useResource } from './useResource';
import { denyResource, invalidateResource, resourceGeneration, updateResource } from './resourceStore';
import {
  getKubernetesClusters, kubernetesRequestError, updateKubernetesCluster,
  type KubernetesCluster, type KubernetesClusterList,
} from '../api/kubernetes';
import { getKubernetesOverview, refreshKubernetesOverview } from '../api/kubernetesOverview';

type Initial = KubernetesCluster | Pick<KubernetesCluster, 'id'>;
const clusterKey = (search: string) => ['kubernetes', 'overview-targets', search];
const unavailable = (err: Error | null) => err instanceof ApiError && [401, 403, 404, 410].includes(err.status);
const LIMIT = 50;

function useTargets(allowed: boolean, initial?: Initial) {
  const explicit = initial && 'revision' in initial ? initial : undefined;
  const [savedSearch, setSearch] = usePageState(allowed ? 'kubernetes:overview:search' : null, '');
  const [savedChoice, setChoice] = usePageState(allowed ? 'kubernetes:overview:choice' : null, initial?.id ?? '');
  // A connection link takes precedence on entry only. Later manual choices are remembered.
  const [landing, setLanding] = useState(explicit?.id);
  const search = landing ? '' : savedSearch;
  const choice = landing ?? savedChoice;
  useLayoutEffect(() => {
    if (!allowed || !landing) return;
    setSearch('');
    setChoice(landing);
    setLanding(undefined);
  }, [allowed, landing, setChoice, setSearch]);
  const [offset, setOffset] = useState(0);
  const list = useResource(clusterKey(search), signal => getKubernetesClusters({ offset: 0, limit: LIMIT, search }, signal),
    { enabled: allowed, staleMs: 0, maxAgeMs: 60_000, cancelOnUnmount: true });
  const more = useResource([...clusterKey(search), offset],
    signal => getKubernetesClusters({ offset, limit: LIMIT, search }, signal),
    { enabled: allowed && offset > 0, volatile: true, staleMs: 0 });
  useEffect(() => {
    const result = more.data;
    if (!offset || !result || more.refreshing || more.error) return;
    updateResource<KubernetesClusterList>(clusterKey(search), prior => {
      if (prior.items.length !== offset) return prior;
      const rows = new Map([...prior.items, ...result.items].map(item => [item.id, item]));
      return { total: result.total, items: [...rows.values()] };
    });
    setOffset(0);
  }, [offset, search, more.data, more.refreshing, more.error]);
  const rows = list.data?.items ?? [];
  const pinned = explicit && !search && choice === explicit.id && !unavailable(list.error)
    && (!list.data || list.data.total > rows.length) && !rows.some(row => row.id === explicit.id);
  const clusters = pinned ? [explicit, ...rows] : rows;
  const cluster = clusters.find(item => item.id === choice)
    ?? (!choice || !explicit || search ? rows.find(item => item.lifecycle === 'active') ?? rows[0] : undefined);
  const selectedId = cluster?.id ?? '';
  const listLoading = list.loading || list.refreshing || more.loading || more.refreshing;
  const listError = list.error || more.error;
  const confirmed = !!cluster && !pinned && !listLoading && !listError;
  return {
    clusters, cluster, selectedId, confirmed, search, listLoading,
    listError: listError ? kubernetesRequestError(listError) : '',
    total: list.data?.total ?? 0, nextOffset: rows.length,
    loadClusters: (append = false, next = 0) => {
      if (append && next > 0) setOffset(next);
      else if (offset && more.error) void more.refresh();
      else void list.refresh();
    },
    selectCluster: setChoice,
    setSearch: (value: string) => { setOffset(0); setSearch(value); },
  };
}

function useActions(target: ReturnType<typeof useTargets>, writable: boolean, key: readonly unknown[]) {
  const { cluster, search, selectedId } = target;
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [failure, setFailure] = useState('');
  const pending = useRef<AbortController>();
  useEffect(() => {
    setNotice(''); setFailure(''); setBusy(false);
    return () => { pending.current?.abort(); pending.current = undefined; };
  }, [selectedId]);
  const run = async (seconds?: 0 | 60 | 300) => {
    if (!writable || !cluster || pending.current) return;
    const controller = new AbortController();
    const generation = resourceGeneration();
    const current = () => !controller.signal.aborted && resourceGeneration() === generation;
    pending.current = controller;
    setBusy(true); setFailure(''); setNotice('');
    try {
      if (seconds === undefined) {
        const result = await refreshKubernetesOverview(selectedId, controller.signal);
        if (!current() || result.cluster_id !== selectedId) return;
        setNotice(result.merged ? '正在采集中，已合并刷新请求' : '已加入采集队列');
      } else {
        const updated = await updateKubernetesCluster(selectedId, {
          collection_interval_seconds: seconds, expected_revision: cluster.revision,
        });
        if (!current() || updated.id !== selectedId) return;
        updateResource<KubernetesClusterList>(clusterKey(search), prior => ({
          ...prior, items: prior.items.map(row => row.id === updated.id ? updated : row),
        }));
      }
      invalidateResource(key);
    } catch (err) {
      if (!current()) return;
      if (err instanceof ApiError && [401, 403].includes(err.status)) denyResource('kubernetes', err);
      else {
        setFailure(kubernetesRequestError(err));
        if (seconds !== undefined) target.loadClusters();
      }
    } finally {
      if (pending.current === controller) { pending.current = undefined; setBusy(false); }
    }
  };
  return { busy, notice, failure, refresh: () => run(), setCollectionInterval: run };
}

export function useKubernetesOverview(allowed: boolean, initialCluster?: Initial) {
  useLayoutEffect(() => {
    if (!allowed) denyResource('kubernetes', new ApiError('集群查看权限已变更', 403));
  }, [allowed]);
  const target = useTargets(allowed, initialCluster);
  const { selectedId, cluster } = target;
  const [pollSeconds, setPollSeconds] = usePageState(allowed ? 'kubernetes:overview:poll' : null, 30);
  const key = ['kubernetes', 'overview-snapshot', selectedId, cluster?.revision];
  const summary = useResource(key, async signal => {
    const result = await getKubernetesOverview(selectedId, signal);
    if (result.cluster_id !== selectedId) throw new ApiError('总览与当前集群不一致，请重试', 409);
    return result;
  }, {
    enabled: allowed && !!selectedId, staleMs: 0, maxAgeMs: 60_000, cancelOnUnmount: true,
    pollMs: data => ['queued', 'running'].includes(data?.collection_state ?? '') ? 2_000 : pollSeconds * 1_000,
  });
  const data = summary.data ?? null;
  const collecting = data?.collection_state === 'queued' || data?.collection_state === 'running';
  const writable = allowed && target.confirmed && cluster?.lifecycle === 'active' && !!data
    && !summary.error && !summary.refreshing;
  const actions = useActions(target, writable, key);
  return {
    ...target, ...actions, data, writable, collecting, pollSeconds, setPollSeconds,
    loading: summary.loading, retry: summary.refresh,
    error: summary.error ? kubernetesRequestError(summary.error) : actions.failure,
  };
}
