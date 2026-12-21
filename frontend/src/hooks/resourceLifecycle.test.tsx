import { act, renderHook } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { apiFetch } from '../api/client';
import { invalidateResources, readResource, updateResource } from './resourceStore';
import { ResourceVisibility, useResource } from './useResource';

afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

it('pauses hidden underlays, holds rows and coalesces missed invalidations on return', async () => {
  vi.useFakeTimers();
  let visible = true;
  const load = vi.fn().mockResolvedValueOnce(0).mockResolvedValue(5);
  const view = renderHook(() => useResource(['cards'], load, { pollMs: 1000 }), {
    wrapper: ({ children }) => <ResourceVisibility.Provider value={visible}>{children}</ResourceVisibility.Provider>,
  });
  await act(async () => vi.advanceTimersByTimeAsync(0));
  visible = false;
  view.rerender();
  await act(async () => {
    invalidateResources(['cards']);
    invalidateResources(['cards']);
    window.dispatchEvent(new Event('focus'));
    await vi.advanceTimersByTimeAsync(5000);
  });
  expect(load).toHaveBeenCalledOnce();
  expect(view.result.current.data).toBe(0);
  visible = true;
  view.rerender();
  expect(view.result.current.data).toBe(0);
  await act(async () => vi.advanceTimersByTimeAsync(0));
  expect(view.result.current.data).toBe(5);
  expect(load).toHaveBeenCalledTimes(2);
});

it('does not serve a clamped background timer past its hard deadline', async () => {
  vi.useFakeTimers();
  const load = vi.fn().mockResolvedValueOnce(4).mockReturnValue(new Promise(() => undefined));
  const view = renderHook(() => useResource(['short'], load, { maxAgeMs: 5000 }));
  await act(async () => vi.advanceTimersByTimeAsync(0));
  vi.setSystemTime(Date.now() + 6000);
  view.rerender();
  expect(view.result.current.data).toBeUndefined();
  await act(async () => document.dispatchEvent(new Event('visibilitychange')));
  expect(load).toHaveBeenCalledTimes(2);
});

it('does not let an outstanding read overwrite an authoritative update', async () => {
  let finish!: (n: number) => void;
  const load = vi.fn().mockResolvedValueOnce(1).mockImplementation(() => new Promise<number>(done => { finish = done; }));
  const view = renderHook(() => useResource<number>(['revision'], load));
  await act(async () => { await Promise.resolve(); });
  act(() => { void view.result.current.refresh(); });
  act(() => updateResource(['revision'], () => 3));
  await act(async () => finish(2));
  expect(view.result.current).toMatchObject({ data: 3, refreshing: false });
});

it('removes a gone object after a 404 while keeping other valid records', async () => {
  const load = vi.fn().mockResolvedValueOnce('old').mockRejectedValueOnce(Object.assign(new Error('gone'), { status: 404 }));
  const view = renderHook(() => useResource(['detail', 1], load));
  renderHook(() => useResource(['detail', 2], async () => 'other'));
  await act(async () => { await Promise.resolve(); });
  await act(async () => view.result.current.refresh());
  expect(view.result.current.data).toBeUndefined();
  expect(readResource(['detail', 2])).toBe('other');
});

it('does not report success for a manual refresh superseded by another write', async () => {
  let finish!: (n: number) => void;
  const load = vi.fn().mockResolvedValueOnce(1)
    .mockImplementationOnce(() => new Promise<number>(done => { finish = done; }))
    .mockReturnValue(new Promise(() => undefined));
  const view = renderHook(() => useResource(['revision'], load));
  await act(async () => { await Promise.resolve(); });
  let confirmed!: Promise<boolean>;
  act(() => { confirmed = view.result.current.refreshConfirmed(); });
  act(() => invalidateResources(['revision']));
  await act(async () => finish(2));
  expect(await confirmed).toBe(false);
});

it('shows an actionable offline state on first visit and automatically recovers with a real zero', async () => {
  const network = vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false);
  const load = vi.fn().mockResolvedValue(0);
  const view = renderHook(() => useResource(['fresh'], load));
  expect(view.result.current.error?.message).toMatch(/离线/);
  expect(view.result.current.loading).toBe(false);
  expect(load).not.toHaveBeenCalled();
  network.mockReturnValue(true);
  await act(async () => window.dispatchEvent(new Event('online')));
  expect(view.result.current).toMatchObject({ data: 0, error: null });
});

it.each([false, true])('expires offline without a phantom loader or late result (in flight: %s)', async inFlight => {
  vi.useFakeTimers();
  const network = vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(true);
  let finish!: (value: number) => void;
  const late = new Promise<number>(resolve => { finish = resolve; });
  const load = vi.fn().mockResolvedValueOnce(42);
  if (inFlight) load.mockReturnValueOnce(late);
  load.mockResolvedValue(0);
  const view = renderHook(() => useResource(['dashboard', 'services'], load, { maxAgeMs: 60_000, pollMs: 30_000 }));
  await act(async () => vi.advanceTimersByTimeAsync(0));
  if (inFlight) act(() => { void view.result.current.refresh(); });
  network.mockReturnValue(false);
  await act(async () => {
    window.dispatchEvent(new Event('offline'));
    await vi.advanceTimersByTimeAsync(59_999);
  });
  expect(view.result.current.data).toBe(42);
  await act(async () => vi.advanceTimersByTimeAsync(1));
  expect(view.result.current).toMatchObject({ data: undefined, loading: false, refreshing: false });
  expect(view.result.current.error?.message).toMatch(/离线/);
  await act(async () => finish(99));
  expect(view.result.current.data).toBeUndefined();
  expect(load).toHaveBeenCalledTimes(inFlight ? 2 : 1);
  network.mockReturnValue(true);
  await act(async () => window.dispatchEvent(new Event('online')));
  expect(view.result.current).toMatchObject({ data: 0, error: null });
});

it('revalidates account, audit, and service dependencies only after the corresponding writes', async () => {
  const users = vi.fn().mockResolvedValue([]), audit = vi.fn().mockResolvedValue([]), services = vi.fn().mockResolvedValue([]);
  renderHook(() => useResource(['users'], users));
  renderHook(() => useResource(['audit-log'], audit));
  renderHook(() => useResource(['observability'], services));
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(null, { status: 204 })));
  await act(async () => { await apiFetch('/api/v1/auth/users/one/asset-access', { method: 'PUT' }); });
  expect(users).toHaveBeenCalledTimes(2);
  expect(audit).toHaveBeenCalledTimes(2);
  expect(services).toHaveBeenCalledOnce();
  await act(async () => { await apiFetch('/api/v1/vulnerabilities/one', { method: 'PATCH' }); });
  expect(services).toHaveBeenCalledTimes(2);
  expect(audit).toHaveBeenCalledTimes(3);
  expect(users).toHaveBeenCalledTimes(2);
});
