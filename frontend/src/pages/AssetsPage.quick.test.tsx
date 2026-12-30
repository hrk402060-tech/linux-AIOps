import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import { ConfigProvider } from 'antd';
import { afterEach, expect, it, vi } from 'vitest';

import { denyResource, resetResources } from '../hooks/resourceStore';
import { useAssetList } from '../hooks/useAssetList';
import type { Asset } from '../types/asset';
import { AssetsPage } from './AssetsPage';

const target: Asset = {
  id: '23', name: 'Demo-23', host: '192.0.2.23', ssh_port: 22, group_name: 'test', labels: [],
  os_family: 'auto', environment: 'test', credential: null, credential_id: null,
  status: 'online', lifecycle_status: 'enabled', lifecycle_reason: null, lifecycle_operator: null,
  archived_at: null, latency_ms: null, check_message: null, last_checked_at: null,
  created_at: '2026-12-01T10:00:00Z', updated_at: '2026-12-02T10:00:00Z',
};
const other = { ...target, id: '03', name: 'Demo-03' };
const metrics = { total: 23, online: 22, production: 0, unknown: 0 };
const reply = (items: Asset[], total = items.length) => Response.json({ items, total, metrics });

vi.setConfig({ testTimeout: 20_000 });
afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); });

it('commits typed text with a quick page click and restores that page without a stray read', async () => {
  vi.useFakeTimers();
  const read = vi.fn().mockResolvedValueOnce(reply([target], 23)).mockResolvedValueOnce(reply([other], 23));
  vi.stubGlobal('fetch', read);
  const view = renderHook(() => useAssetList(null, ''));
  await act(async () => vi.advanceTimersByTimeAsync(1));
  act(() => view.result.current.change({ query: 'Demo- ' }));
  act(() => view.result.current.pagination.onChange(2));
  await act(async () => vi.advanceTimersByTimeAsync(500));
  expect(read.mock.calls.map(([url]) => url)).toEqual([
    '/api/v1/assets?offset=0&limit=10', '/api/v1/assets?offset=10&limit=10&query=Demo-',
  ]);
  expect(view.result.current).toMatchObject({ page: 2, assets: [other] });
  view.unmount();
  const restored = renderHook(() => useAssetList(null, ''));
  expect(restored.result.current).toMatchObject({ page: 2, filters: { query: 'Demo- ' }, assets: [other] });
  expect(read).toHaveBeenCalledTimes(2);
});

it.each([true, false])('keeps the menu only for a matching asset after a slow search (same ID: %s)', async same => {
  let finish!: (response: Response) => void;
  const pending = new Promise<Response>(resolve => { finish = resolve; });
  const read = vi.fn().mockResolvedValueOnce(reply([target, other])).mockReturnValueOnce(pending);
  vi.stubGlobal('fetch', read);
  const view = vi.fn();
  render(<ConfigProvider theme={{ token: { motion: false } }}><AssetsPage onViewFindings={view} /></ConfigProvider>);
  const more = await screen.findByRole('button', { name: `更多操作 ${target.name}` });
  const input = screen.getByPlaceholderText('搜索名称、地址、分组或标签');
  const match = same ? target : other;
  fireEvent.change(input, { target: { value: match.name } });
  fireEvent.click(more);
  await waitFor(() => expect(read).toHaveBeenCalledTimes(2));
  await act(async () => finish(reply([match])));
  await screen.findByText(match.name);
  if (same) {
    fireEvent.click(await screen.findByRole('menuitem', { name: `查看 ${target.name} 漏洞` }));
    expect(view).toHaveBeenCalledExactlyOnceWith(target.id);
  } else {
    expect(screen.queryByRole('menu')).toBeNull();
    fireEvent.change(input, { target: { value: '' } });
    await screen.findByText(target.name);
    expect(screen.queryByRole('menu')).toBeNull();
    expect(view).not.toHaveBeenCalled();
  }
});

it('rejects writes with a different ID even when the target row is on this page', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(reply([target], 23)));
  const { result } = renderHook(() => useAssetList(null, ''));
  await waitFor(() => expect(result.current.assets).toEqual([target]));
  const snapshot = result.current.data;
  act(() => result.current.syncAsset(target.id, other));
  expect(result.current.data).toBe(snapshot);
});

it('removes an edited nonmatch from the filtered total only, without losing the lifecycle KPI', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(reply([target])));
  const { result } = renderHook(() => useAssetList(null, target.name));
  await waitFor(() => expect(result.current.assets).toEqual([target]));
  act(() => result.current.syncAsset(target.id, { ...target, name: 'updated-name' }));
  expect(result.current.data).toEqual({ items: [], total: 0, metrics });
});

it.each(['expiry', 'lifecycle', 'denied', 'identity'])('reuses just the metrics during a search until %s', async reason => {
  vi.useFakeTimers();
  const read = vi.fn().mockResolvedValueOnce(reply([target], 23)).mockReturnValue(new Promise<Response>(() => undefined));
  vi.stubGlobal('fetch', read);
  const { result } = renderHook(() => useAssetList(null, ''));
  await act(async () => vi.advanceTimersByTimeAsync(1));
  act(() => result.current.change({ query: other.name }));
  await act(async () => vi.advanceTimersByTimeAsync(301));
  expect(result.current.assets).toEqual([]);
  expect(result.current.metrics).toEqual(metrics);
  expect(read).toHaveBeenCalledTimes(2);
  if (reason === 'expiry') {
    await act(async () => vi.advanceTimersByTimeAsync(60_000));
    expect(read).toHaveBeenCalledTimes(2);
  }
  if (reason === 'lifecycle') act(() => result.current.change({ lifecycle: 'archived' }));
  if (reason === 'denied') act(() => denyResource('assets', Object.assign(new Error('denied'), { status: 403 })));
  if (reason === 'identity') act(() => resetResources());
  expect(result.current.metrics).toBeUndefined();
});

it('does not count a creation again if an authoritative refresh already included it outside the page', async () => {
  const read = vi.fn().mockResolvedValueOnce(reply([target], 23))
    .mockResolvedValueOnce(reply([target], 24));
  vi.stubGlobal('fetch', read);
  const { result } = renderHook(() => useAssetList(null, ''));
  await waitFor(() => expect(result.current.data?.total).toBe(23));
  const save = result.current.syncAsset;
  await act(async () => result.current.refresh());
  act(() => save(other.id, other, 'create'));
  expect(result.current.data?.total).toBe(24);
  expect(result.current.assets).toEqual([target]);
});
