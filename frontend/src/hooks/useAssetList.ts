import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import {
  ASSET_PAGE_SIZE, assetListKey, assetListResourceKey, getAssetsPage,
  normalizeAssetListFilters, type AssetListFilters, type AssetPage,
} from '../api/assets';
import { assetCheckState } from '../utils/assets';
import type { Asset } from '../types/asset';
import { resourceGeneration, updateResource, type ResourceKey } from './resourceStore';
import { useCachedResource, usePageState } from './useResource';
import { usePagedResource } from './usePagedResource';

const queryDebounceMs = 300;

function lifecycleMatches(asset: Asset, lifecycle: string): boolean {
  return lifecycle === 'all' || asset.lifecycle_status === lifecycle
    || (lifecycle === 'active' && asset.lifecycle_status !== 'archived');
}

function matchesFilters(asset: Asset, filters: AssetListFilters): boolean {
  const keyword = filters.query.trim().toLowerCase();
  return lifecycleMatches(asset, filters.lifecycle)
    && (!keyword || `${asset.name} ${asset.host} ${asset.group_name} ${(asset.labels ?? []).join(' ')}`.toLowerCase().includes(keyword))
    && (filters.status === 'all' || assetCheckState(asset).status === filters.status)
    && (filters.osFamily === 'all' || asset.os_family === filters.osFamily)
    && (!filters.searchAssetId || asset.id === filters.searchAssetId);
}

function assetCounts(asset: Asset) {
  return {
    online: asset.status === 'online' ? 1 : 0,
    production: asset.environment === 'production' ? 1 : 0,
    unknown: assetCheckState(asset).status === 'unknown' ? 1 : 0,
  };
}

function adjustedMetrics(page: AssetPage, oldAsset: Asset | undefined, newAsset: Asset | undefined, lifecycle: string) {
  const oldInScope = oldAsset ? lifecycleMatches(oldAsset, lifecycle) : false;
  const newInScope = newAsset ? lifecycleMatches(newAsset, lifecycle) : false;
  if (!oldInScope && !newInScope) return page.metrics;
  const next = { ...page.metrics };
  if (oldAsset && oldInScope) {
    const counts = assetCounts(oldAsset);
    next.total -= 1; next.online -= counts.online;
    next.production -= counts.production; next.unknown -= counts.unknown;
  }
  if (newAsset && newInScope) {
    const counts = assetCounts(newAsset);
    next.total += 1; next.online += counts.online;
    next.production += counts.production; next.unknown += counts.unknown;
  }
  return next;
}

function updatePage(
  page: AssetPage, id: string, asset: Asset | undefined, filters: AssetListFilters,
  pageNumber: number, create: boolean,
): AssetPage {
  const oldItem = page.items.find(item => item.id === id);
  if (asset && asset.id !== id) return page;
  if (asset && oldItem && Date.parse(asset.updated_at) < Date.parse(oldItem.updated_at)) return page;
  let items = page.items;
  let total = page.total;
  if (asset) {
    const matches = matchesFilters(asset, filters);
    if (oldItem) {
      if (matches) {
        items = items.map(item => item.id === id ? asset : item);
      } else {
        items = items.filter(item => item.id !== id);
        total -= 1;
      }
    } else {
      if (!create) return page;
      const metrics = adjustedMetrics(page, undefined, asset, filters.lifecycle);
      if (!matches) return metrics === page.metrics ? page : { ...page, metrics };
      return {
        ...page, items: pageNumber === 1 ? [asset, ...items].slice(0, ASSET_PAGE_SIZE) : items,
        total: Math.max(0, total + 1), metrics,
      };
    }
  } else if (oldItem) {
    items = items.filter(item => item.id !== id);
    total -= 1;
  } else return page;
  return {
    ...page, items, total: Math.max(0, total),
    metrics: adjustedMetrics(page, oldItem, asset, filters.lifecycle),
  };
}

function useAssetMetrics(filters: AssetListFilters, page: number, data: AssetPage | undefined) {
  const scope = `${resourceGeneration()}:${filters.lifecycle}`;
  const source = useRef<{ scope: string; key: ResourceKey } | null>(null);
  const previous = useCachedResource<AssetPage>(!data && source.current?.scope === scope ? source.current.key : null);
  useLayoutEffect(() => {
    if (data) source.current = { scope, key: assetListResourceKey(filters, page) };
    else if (!previous) source.current = null;
  }, [scope, filters, page, data, previous]);
  return data?.metrics ?? previous?.metrics;
}

export function useAssetList(initialAssetId: string | null, initialQuery: string) {
  const stateKey = (name: string) => initialAssetId || initialQuery ? null : `assets:${name}`;
  const [storedFilters, setStoredFilters] = usePageState<Partial<AssetListFilters>>(stateKey('list'), {
    query: initialQuery, searchAssetId: initialAssetId, status: 'all', osFamily: 'all', lifecycle: 'active',
  });
  const filters = useMemo(() => normalizeAssetListFilters(storedFilters), [storedFilters]);
  const [applied, setApplied] = useState(() => ({ query: filters.query.trim(), searchAssetId: filters.searchAssetId }));
  const desiredQuery = filters.query.trim();
  const desiredAssetId = filters.searchAssetId;
  const generation = resourceGeneration();
  const effectiveFilters = useMemo<AssetListFilters>(() => ({
    ...filters, query: applied.query, searchAssetId: applied.searchAssetId,
  }), [filters, applied]);
  const list = usePagedResource(
    assetListKey(effectiveFilters),
    (page, signal) => getAssetsPage(effectiveFilters, page, signal),
    { volatile: false, maxAgeMs: 60_000, pollMs: 60_000, pageStateKey: stateKey('page') },
  );
  const { page, setPage, setPageForKey } = list;
  const pendingSearch = desiredQuery !== applied.query || desiredAssetId !== applied.searchAssetId;
  useEffect(() => {
    if (!pendingSearch) return;
    const timer = window.setTimeout(() => {
      setApplied({ query: desiredQuery, searchAssetId: desiredAssetId });
      setPage(1);
    }, queryDebounceMs);
    return () => window.clearTimeout(timer);
  }, [pendingSearch, desiredAssetId, desiredQuery, setPage]);

  const lastPage = list.data ? Math.max(1, Math.ceil(list.data.total / ASSET_PAGE_SIZE)) : page;
  useEffect(() => {
    if (page > lastPage) setPage(lastPage);
  }, [lastPage, page, setPage]);
  const data = page > lastPage ? undefined : list.data;
  const metrics = useAssetMetrics(effectiveFilters, page, list.data);

  const changePage = (next: number) => {
    if (!pendingSearch) return setPage(next);
    setApplied({ query: desiredQuery, searchAssetId: desiredAssetId });
    setPageForKey(next, assetListKey(filters));
  };

  const change = (patch: Partial<AssetListFilters>) => {
    const queryOnly = Object.keys(patch).every(key => key === 'query' || key === 'searchAssetId');
    const next = normalizeAssetListFilters({ ...filters, ...patch });
    setStoredFilters(previous => ({ ...normalizeAssetListFilters(previous), ...patch }));
    if (queryOnly) return;
    setPage(1);
    setApplied({ query: next.query.trim(), searchAssetId: next.searchAssetId });
  };

  const syncAsset = (id: string, asset?: Asset, mode: 'create' | 'update' = 'update') => {
    if (generation !== resourceGeneration()) return;
    const pages = new Set([list.requestedPage, page]);
    for (const pageNumber of pages) {
      updateResource<AssetPage>(assetListResourceKey(effectiveFilters, pageNumber), current =>
        updatePage(current, id, asset, effectiveFilters, pageNumber, mode === 'create' && current === data));
    }
  };

  return {
    ...list, data, filters, change, syncAsset,
    assets: data?.items ?? [],
    metrics,
    pagination: {
      current: page, pageSize: ASSET_PAGE_SIZE, total: data?.total ?? 0, showSizeChanger: false,
      onChange: changePage,
    },
  };
}
