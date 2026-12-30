import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import type { AssetPage } from '../api/assets';
import type { Asset } from '../types/asset';
import { invalidateResources, resetResources } from './resourceStore';
import { useAssetList } from './useAssetList';

const asset: Asset = {
  id: 'asset-1', name: 'node-1', host: '192.0.2.10', ssh_port: 22,
  os_family: 'openeuler', environment: 'production', group_name: '核心业务', labels: ['database'],
  credential_id: null, credential: null, status: 'unknown', lifecycle_status: 'enabled',
  lifecycle_reason: null, lifecycle_operator: null, archived_at: null, latency_ms: null,
  check_message: null, last_checked_at: null,
  created_at: '2026-09-01T00:00:00Z', updated_at: '2026-09-01T00:00:00Z',
};

function assetPage(items: Asset[], total = items.length): AssetPage {
  return {
    items, total,
    metrics: {
      total: items.filter(item => item.lifecycle_status !== 'archived').length,
      online: items.filter(item => item.status === 'online').length,
      production: items.filter(item => item.environment === 'production').length,
      unknown: items.filter(item => item.status === 'unknown').length,
    },
  };
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((done, fail) => { resolve = done; reject = fail; });
  return { promise, resolve, reject };
}

afterEach(() => { resetResources(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

it('ignores a stale write response without changing the page, metrics or filtering', async () => {
  const current = {
    ...asset, name: '新名称', status: 'online' as const, updated_at: '2026-09-10T00:00:00Z',
  };
  const page = assetPage([current]);
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json(page)));
  const view = renderHook(() => useAssetList(null, ''));
  await waitFor(() => expect(view.result.current.data).toEqual(page));
  const before = view.result.current.data;
  act(() => {
    view.result.current.syncAsset(current.id, {
      ...asset, name: '旧名称', status: 'offline', updated_at: '2026-09-01T00:00:00Z',
    }, 'update');
  });
  expect(view.result.current.data).toBe(before);
  expect(view.result.current.data?.metrics).toEqual(page.metrics);
  expect(view.result.current.data?.items[0]).toMatchObject({ name: '新名称', status: 'online' });
});

it('does not invent a row, total or metric increase for updates whose row is on another page', async () => {
  const page = assetPage([asset]);
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json(page)));
  const view = renderHook(() => useAssetList(null, ''));
  await waitFor(() => expect(view.result.current.data).toEqual(page));
  const before = view.result.current.data;
  const otherPageAsset = {
    ...asset, id: 'asset-2', status: 'online' as const, updated_at: '2026-09-02T00:00:00Z',
  };
  act(() => { view.result.current.syncAsset(otherPageAsset.id, otherPageAsset, 'update'); });
  expect(view.result.current.data).toBe(before);
  expect(view.result.current.data?.items).toHaveLength(1);
  expect(view.result.current.data?.total).toBe(1);
  expect(view.result.current.data?.metrics).toEqual(page.metrics);
});

it('syncs a newly created asset into the current page and metrics', async () => {
  const page = assetPage([asset]);
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json(page)));
  const view = renderHook(() => useAssetList(null, ''));
  await waitFor(() => expect(view.result.current.data).toEqual(page));
  const created = {
    ...asset, id: 'asset-new', name: 'new-node', status: 'online' as const,
    updated_at: '2026-09-11T00:00:00Z',
  };
  act(() => { view.result.current.syncAsset(created.id, created, 'create'); });
  expect(view.result.current.data?.items.map(item => item.id)).toEqual(['asset-new', 'asset-1']);
  expect(view.result.current.data?.total).toBe(2);
  expect(view.result.current.data?.metrics).toEqual({ total: 2, online: 1, production: 2, unknown: 1 });
});

it('keeps the post-write authoritative refresh running while applying an optimistic update', async () => {
  const first = assetPage([asset]);
  const authoritative = assetPage([
    { ...asset, name: 'server-authoritative', status: 'online', updated_at: '2026-09-12T00:00:00Z' },
  ]);
  const refresh = deferred<Response>();
  const fetchMock = vi.fn()
    .mockResolvedValueOnce(Response.json(first))
    .mockReturnValueOnce(refresh.promise);
  vi.stubGlobal('fetch', fetchMock);
  const view = renderHook(() => useAssetList(null, ''));
  await waitFor(() => expect(view.result.current.data).toEqual(first));
  act(() => { invalidateResources(['assets']); });
  await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
  const signal = fetchMock.mock.calls[1][1].signal as AbortSignal;
  const optimistic = {
    ...asset, name: 'optimistic', status: 'online' as const, updated_at: '2026-09-11T00:00:00Z',
  };
  act(() => { view.result.current.syncAsset(optimistic.id, optimistic, 'update'); });
  expect(signal.aborted).toBe(false);
  expect(view.result.current.data?.items[0]).toMatchObject({ name: 'optimistic', status: 'online' });
  await act(async () => { refresh.resolve(Response.json(authoritative)); await refresh.promise; });
  await waitFor(() => expect(view.result.current.data).toEqual(authoritative));
  expect(signal.aborted).toBe(false);
  expect(view.result.current.data?.items[0]).toMatchObject({ name: 'server-authoritative', status: 'online' });
});

it('keeps consecutive page failures and retries pinned to the requested page', async () => {
  const page1 = assetPage([{ ...asset, id: 'p1' }], 35);
  const page2 = assetPage([{ ...asset, id: 'p2' }], 35);
  const page3 = assetPage([{ ...asset, id: 'p3' }], 35);
  let page2Attempts = 0;
  let page3Attempts = 0;
  const fetchMock = vi.fn((input: RequestInfo | URL) => {
    const url = new URL(String(input), 'http://localhost');
    const offset = Number(url.searchParams.get('offset') ?? '0');
    if (offset === 10) {
      page2Attempts += 1;
      return page2Attempts === 1 ? Promise.reject(new Error('第2页失败')) : Promise.resolve(Response.json(page2));
    }
    if (offset === 20) {
      page3Attempts += 1;
      return page3Attempts === 1 ? Promise.reject(new Error('第3页失败')) : Promise.resolve(Response.json(page3));
    }
    return Promise.resolve(Response.json(page1));
  });
  vi.stubGlobal('fetch', fetchMock);
  const view = renderHook(() => useAssetList(null, ''));
  await waitFor(() => expect(view.result.current.data?.items[0].id).toBe('p1'));

  act(() => view.result.current.setPage(2));
  await waitFor(() => expect(view.result.current.error?.message).toBe('第2页失败'));
  expect(view.result.current).toMatchObject({ page: 1, requestedPage: 2 });
  expect(view.result.current.data?.items[0].id).toBe('p1');

  act(() => view.result.current.setPage(3));
  await waitFor(() => expect(view.result.current.error?.message).toBe('第3页失败'));
  expect(view.result.current).toMatchObject({ page: 1, requestedPage: 3 });
  expect(view.result.current.data?.items[0].id).toBe('p1');

  act(() => { void view.result.current.refresh(); });
  await waitFor(() => expect(view.result.current.data?.items[0].id).toBe('p3'));
  expect(view.result.current).toMatchObject({ page: 3, requestedPage: 3, error: null });

  act(() => view.result.current.setPage(2));
  await waitFor(() => expect(view.result.current.data?.items[0].id).toBe('p2'));
  expect(view.result.current).toMatchObject({ page: 2, requestedPage: 2, error: null });
  expect(fetchMock.mock.calls.map(([url]) => new URL(String(url), 'http://localhost').searchParams.get('offset')))
    .toEqual(['0', '10', '20', '20', '10']);
});
