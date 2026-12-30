import { ApiError, apiFetch } from './client';
import { apiErrorMessage } from '../utils/api-error-message';
import type { Asset, AssetCleanupPreview, AssetCreate, AssetLifecycleStatus, AssetStatus, AssetUpdate } from '../types/asset';

const endpoint = '/api/v1/assets';
export const ASSET_PAGE_SIZE = 10;

export interface AssetListFilters {
  query: string;
  searchAssetId: string | null;
  status: AssetStatus | 'all';
  osFamily: string;
  lifecycle: string;
}

export interface AssetListMetrics {
  total: number;
  online: number;
  production: number;
  unknown: number;
}

export interface AssetPage {
  items: Asset[];
  total: number;
  metrics: AssetListMetrics;
}

export const defaultAssetListFilters: AssetListFilters = {
  query: '', searchAssetId: null, status: 'all', osFamily: 'all', lifecycle: 'active',
};
const lifecycles = ['active', 'enabled', 'disabled', 'archived', 'all'];

export function normalizeAssetListFilters(value?: Partial<AssetListFilters> | null): AssetListFilters {
  const rawStatus = value?.status;
  const status: AssetListFilters['status'] = rawStatus === 'unknown' || rawStatus === 'online' || rawStatus === 'offline'
    ? rawStatus : 'all';
  const lifecycle = typeof value?.lifecycle === 'string' && lifecycles.includes(value.lifecycle)
    ? value.lifecycle : 'active';
  return {
    query: typeof value?.query === 'string' ? value.query : defaultAssetListFilters.query,
    searchAssetId: typeof value?.searchAssetId === 'string' ? value.searchAssetId : null,
    status,
    osFamily: typeof value?.osFamily === 'string' ? value.osFamily : 'all',
    lifecycle,
  };
}

export function assetListKey(filters: AssetListFilters): readonly unknown[] {
  return [
    'assets', 'page', filters.lifecycle, filters.query.trim(),
    filters.status === 'all' ? '' : filters.status,
    filters.osFamily === 'all' ? '' : filters.osFamily,
    filters.searchAssetId ?? '',
  ];
}

export function assetListResourceKey(filters: AssetListFilters, page: number): readonly unknown[] {
  return [...assetListKey(filters), page];
}

export function assetListUrl(filters: AssetListFilters, page: number): string {
  const params = new URLSearchParams();
  params.set('offset', String((page - 1) * ASSET_PAGE_SIZE));
  params.set('limit', String(ASSET_PAGE_SIZE));
  if (filters.lifecycle !== 'active') params.set('lifecycle', filters.lifecycle);
  const query = filters.query.trim();
  if (query) params.set('query', query);
  if (filters.status !== 'all') params.set('status', filters.status);
  if (filters.osFamily !== 'all') params.set('os_family', filters.osFamily);
  if (filters.searchAssetId) params.set('asset_id', filters.searchAssetId);
  return `${endpoint}?${params.toString()}`;
}

export function getAssetsPage(filters: AssetListFilters, page: number, signal?: AbortSignal): Promise<AssetPage> {
  return request<AssetPage>(assetListUrl(filters, page),
    signal ? { signal: AbortSignal.any([signal, AbortSignal.timeout(10_000)]) } : undefined);
}

async function request<T>(url: string, options?: RequestInit): Promise<T> {
  const response = await apiFetch(url, {
    ...options,
    headers: {
      'Content-Type': 'application/json',
      ...options?.headers,
    },
  });
  if (!response.ok) {
    const body = (await response.json().catch(() => null)) as { detail?: unknown } | null;
    throw new ApiError(apiErrorMessage(body?.detail, '请求失败，请稍后重试'), response.status);
  }
  return response.status === 204 ? (undefined as T) : ((await response.json()) as T);
}

export function getAssets(lifecycle = 'active', signal?: AbortSignal): Promise<Asset[]> {
  const url = lifecycle === 'active' ? endpoint : endpoint + '?lifecycle=' + encodeURIComponent(lifecycle);
  return request<Asset[]>(url, signal ? { signal: AbortSignal.any([signal, AbortSignal.timeout(10_000)]) } : undefined);
}

export function createAsset(payload: AssetCreate): Promise<Asset> {
  return request<Asset>(endpoint, { method: 'POST', body: JSON.stringify(payload) });
}

export function updateAsset(id: string, payload: AssetUpdate): Promise<Asset> {
  return request<Asset>(`${endpoint}/${id}`, { method: 'PATCH', body: JSON.stringify(payload) });
}

export function deleteAsset(id: string): Promise<void> {
  return request<void>(`${endpoint}/${id}`, { method: 'DELETE' });
}

export function updateAssetLifecycle(
  id: string, status: AssetLifecycleStatus, reason: string,
): Promise<Asset> {
  return request<Asset>(`${endpoint}/${id}/lifecycle`, {
    method: 'PATCH', body: JSON.stringify({ status, reason }),
  });
}

export function getAssetCleanupPreview(id: string): Promise<AssetCleanupPreview> {
  return request<AssetCleanupPreview>(`${endpoint}/${id}/cleanup-preview`);
}

export function cleanupAsset(
  id: string, reason: string, confirmation: string,
): Promise<{ status: string; audit_id: string }> {
  return request(`${endpoint}/${id}/cleanup`, {
    method: 'POST', body: JSON.stringify({ reason, confirmation }),
  });
}

export function checkAsset(id: string): Promise<Asset> {
  return request<Asset>(`${endpoint}/${id}/check`, { method: 'POST' });
}

export function probeSshHostKey(id: string): Promise<import('../types/asset').SshHostKeyProbe> {
  return request(`${endpoint}/${id}/ssh-host-key/probe`, { method: 'POST' });
}

export function getSshHostKey(id: string): Promise<import('../types/asset').SshHostKeyRegistration> {
  return request(`${endpoint}/${id}/ssh-host-key`);
}

export function confirmSshHostKey(id: string, fingerprint: string): Promise<import('../types/asset').SshHostKeyRegistration> {
  return request(`${endpoint}/${id}/ssh-host-key/confirm`, {
    method: 'POST', body: JSON.stringify({ fingerprint }),
  });
}
