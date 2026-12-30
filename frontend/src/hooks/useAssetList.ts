import { useEffect, useMemo } from 'react';
import { getAssets } from '../api/assets';
import { assetCheckState } from '../utils/assets';
import type { Asset, AssetStatus } from '../types/asset';
import { resourceGeneration, updateResource } from './resourceStore';
import { usePageState, useResource } from './useResource';

interface AssetFilters {
  query: string;
  searchAssetId: string | null;
  status: AssetStatus | 'all';
  osFamily: string;
  lifecycle: string;
  page: number;
}

const lifecycles = ['active', 'enabled', 'disabled', 'archived', 'all'];
const pageSize = 10;

function updateLists(generation: number, id: string, asset?: Asset): void {
  if (generation !== resourceGeneration()) return;
  for (const lifecycle of lifecycles) {
    updateResource<Asset[]>(['assets', lifecycle], items => {
      const index = items.findIndex(item => item.id === id);
      if (asset && index >= 0 && Date.parse(items[index].updated_at) > Date.parse(asset.updated_at)) return items;
      const matches = asset && (lifecycle === 'all' || asset.lifecycle_status === lifecycle
        || (lifecycle === 'active' && asset.lifecycle_status !== 'archived'));
      if (!matches) return index < 0 ? items : items.filter(item => item.id !== id);
      if (index < 0) return [asset, ...items];
      return items.map(item => item.id === id ? asset : item);
    });
  }
}

export function useAssetList(initialAssetId: string | null, initialQuery: string) {
  const [filters, setFilters] = usePageState<AssetFilters>(initialAssetId || initialQuery ? null : 'assets:list', {
    query: initialQuery, searchAssetId: initialAssetId, status: 'all', osFamily: 'all', lifecycle: 'active', page: 1,
  });
  const { lifecycle, page, query, searchAssetId, status, osFamily } = filters;
  const generation = resourceGeneration();
  const resource = useResource(['assets', lifecycle], signal => getAssets(lifecycle, signal), { pollMs: 60_000 });
  const { data } = resource;
  const filtered = useMemo(() => {
    const keyword = query.trim().toLowerCase();
    return data?.filter(item => (!searchAssetId || item.id === searchAssetId)
      && (!keyword || `${item.name} ${item.host} ${item.group_name} ${item.labels.join(' ')}`.toLowerCase().includes(keyword))
      && (status === 'all' || assetCheckState(item).status === status) && (osFamily === 'all' || item.os_family === osFamily));
  }, [data, osFamily, query, searchAssetId, status]);
  const current = filtered ? Math.min(page, Math.max(1, Math.ceil(filtered.length / pageSize))) : page;
  useEffect(() => {
    if (current !== page) setFilters(previous => ({ ...previous, page: current }));
  }, [current, page, setFilters]);
  const change = (patch: Partial<AssetFilters>) => setFilters(previous => ({ ...previous, page: 1, ...patch }));
  const syncAsset = (id: string, asset?: Asset) => updateLists(generation, id, asset);
  return {
    ...resource, filters, filtered, change, syncAsset,
    pagination: { current, pageSize, showSizeChanger: false, onChange: (page: number) => change({ page }) },
  };
}
