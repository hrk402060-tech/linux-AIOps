import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { apiFetch, ApiError } from '../api/client';
import { admin } from '../test/cmdbFixtures';
import { warmPage } from './navigationData';
import { invalidateResource, prefetchResource, readResource, resetResources } from './resourceStore';
import { useResource } from './useResource';

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

it('rejects a late result after targeted invalidation without rereading siblings', async () => {
  let finish!: (value: string) => void;
  const old = new Promise<string>(resolve => { finish = resolve; });
  const load = vi.fn().mockReturnValueOnce(old).mockResolvedValue('current');
  const sibling = vi.fn().mockResolvedValue('unchanged');
  const key = ['knowledge', 'coverage'];
  const { result } = renderHook(() => useResource(key, load));
  renderHook(() => useResource(['knowledge', 'sync-runs'], sibling));
  await act(async () => { invalidateResource(key); });
  expect(load.mock.calls[0][0].aborted).toBe(true);
  expect(result.current.data).toBe('current');
  await act(async () => { finish('obsolete'); await old; });
  expect(result.current.data).toBe('current');
  expect(load).toHaveBeenCalledTimes(2);
  expect(sibling).toHaveBeenCalledOnce();
});

it('drops a view-only result after its last subscriber leaves', async () => {
  const key = ['activity', 'preview'];
  const load = vi.fn().mockResolvedValue('confirmed');
  const mount = () => renderHook(() => useResource(key, load, { volatile: true }));
  const first = mount();
  const second = mount();
  await waitFor(() => expect(second.result.current.data).toBe('confirmed'));
  first.unmount();
  await Promise.resolve();
  expect(second.result.current.data).toBe('confirmed');
  second.unmount();
  await Promise.resolve();
  expect(readResource(key)).toBeUndefined();
  expect(load).toHaveBeenCalledOnce();
});

it('revokes cached assets when a separate legacy list read is denied, but preserves them on a write denial', async () => {
  const key = ['assets', 'enabled'];
  await prefetchResource(key, async () => [1]);
  vi.stubGlobal('fetch', vi.fn(async () => new Response(null, { status: 403 })));
  await apiFetch('/api/v1/assets', { method: 'POST' });
  expect(readResource(key)).toEqual([1]);
  await apiFetch('/api/v1/assets?lifecycle=active');
  expect(readResource(key)).toBeUndefined();
});

it('reopens a previously disabled picker after its cached result was reclaimed', async () => {
  vi.useFakeTimers();
  const load = vi.fn().mockResolvedValueOnce(['old']).mockResolvedValueOnce(['new']);
  const picker = renderHook((enabled) => useResource<string[]>(['assets', 'active'], load, {
    enabled, maxAgeMs: 1_000,
  }), { initialProps: true });
  await act(async () => { await Promise.resolve(); });
  expect(picker.result.current.data).toEqual(['old']);
  picker.rerender(false);
  await act(async () => vi.advanceTimersByTimeAsync(1_100));
  expect(readResource(['assets', 'active'])).toBeUndefined();
  picker.rerender(true);
  expect(picker.result.current.data).toBeUndefined();
  await act(async () => { await Promise.resolve(); });
  expect(picker.result.current.data).toEqual(['new']);
});

it('rejoins the live resource after an unused picker is evicted under memory pressure', async () => {
  const load = vi.fn().mockResolvedValue(['fresh']);
  const picker = renderHook((enabled) => useResource(['assets', 'active'], load, { enabled }), { initialProps: false });
  for (let index = 0; index < 80; index++) await prefetchResource(['history', index], async () => index);
  picker.rerender(true);
  await act(async () => { await Promise.resolve(); });
  expect(picker.result.current.data).toEqual(['fresh']);
});

it('clears all filtered pages of a forbidden resource and ignores a pending response from another page', async () => {
  let complete!: (value: string) => void;
  const late = new Promise<string>(done => { complete = done; });
  const load = vi.fn().mockResolvedValueOnce('first').mockRejectedValueOnce(new ApiError('denied', 403));
  const first = renderHook(() => useResource(['events', 1], load));
  const second = renderHook(() => useResource(['events', 2], () => late));
  await prefetchResource(['events', 3], async () => 'third');
  await prefetchResource(['assets', 'active'], async () => 'other domain');
  await waitFor(() => expect(first.result.current.data).toBe('first'));
  await act(async () => first.result.current.refresh());
  await act(async () => complete('late'));
  expect(first.result.current.data).toBeUndefined();
  expect(second.result.current.data).toBeUndefined();
  expect(readResource(['events', 3])).toBeUndefined();
  expect(readResource(['assets', 'active'])).toBe('other domain');
});

it('only preloads an authorized, safe page while online and ignores late results after logout', async () => {
  let respond!: (value: Response) => void;
  const request = vi.fn(() => new Promise<Response>(done => { respond = done; }));
  vi.stubGlobal('fetch', request);
  await warmPage('assets', { ...admin, role: 'operator', permissions: ['incidents:read'] });
  await warmPage('assets', { ...admin, enabled: false });
  await warmPage('assets', { ...admin, must_change_password: true });
  await warmPage('terminal', admin);
  await warmPage('credentials', admin);
  const online = vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false);
  await warmPage('assets', admin);
  online.mockRestore();
  expect(request).not.toHaveBeenCalled();
  const preload = warmPage('assets', admin);
  expect(request).toHaveBeenCalledOnce();
  resetResources();
  respond(Response.json([{ id: 'old-scope' }]));
  await preload;
  expect(readResource(['assets', 'active'])).toBeUndefined();
});

it('refreshes observed related reads only after successful writes and never coalesces the writes themselves', async () => {
  const catalog = vi.fn().mockResolvedValue('catalog');
  const overview = vi.fn().mockResolvedValue('overview');
  const unrelated = vi.fn().mockResolvedValue('system');
  renderHook(() => useResource(['cmdb', 'active'], catalog));
  renderHook(() => useResource(['observability'], overview));
  renderHook(() => useResource(['system'], unrelated));
  const request = vi.fn().mockResolvedValueOnce(new Response(null, { status: 409 }))
    .mockResolvedValue(new Response(null, { status: 204 }));
  vi.stubGlobal('fetch', request);
  const save = () => apiFetch('/api/v1/cmdb/services/1', { method: 'PATCH' });
  await act(async () => { await save(); });
  expect(catalog).toHaveBeenCalledOnce();
  expect(overview).toHaveBeenCalledOnce();
  await act(async () => { await save(); });
  expect(catalog).toHaveBeenCalledTimes(2);
  expect(overview).toHaveBeenCalledTimes(2);
  expect(unrelated).toHaveBeenCalledOnce();
  expect(request).toHaveBeenCalledTimes(2);
});
