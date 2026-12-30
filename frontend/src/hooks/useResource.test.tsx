import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { usePageState, useResource } from './useResource';
import { invalidateResources, prefetchResource, readResource, resetResources } from './resourceStore';

afterEach(() => { vi.restoreAllMocks(); vi.useRealTimers(); });

function pending<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(done => { resolve = done; });
  return { promise, resolve };
}

it('only cancels an opted-in request after its last subscriber leaves, and ignores the late response', async () => {
  const late = pending<string>();
  const load = vi.fn((_signal: AbortSignal) => late.promise);
  const mount = () => renderHook(() => useResource(['detail', 'a'], load, { cancelOnUnmount: true }));
  const first = mount(), second = mount();
  const signal = load.mock.calls[0][0];
  expect(load).toHaveBeenCalledOnce();
  await act(async () => first.unmount());
  expect(signal.aborted).toBe(false);
  await act(async () => second.unmount());
  expect(signal.aborted).toBe(true);
  await act(async () => late.resolve('obsolete'));
  expect(readResource(['detail', 'a'])).toBeUndefined();
  const persistent = renderHook(() => useResource(['ordinary'], load));
  await act(async () => persistent.unmount());
  expect(load.mock.calls[1][0].aborted).toBe(false);
  expect(readResource(['ordinary'])).toBe('obsolete');
});

it('joins a hover request, restores the result synchronously and keeps real zero during a slow recheck', async () => {
  const next = pending<number>();
  const fetchData = vi.fn(() => next.promise);
  const preload = prefetchResource(['events', { a: 1, b: 2 }], fetchData);
  const mount = () => renderHook(() => useResource(['events', { b: 2, a: 1 }], fetchData, { staleMs: 0 }));
  const first = mount();
  expect(first.result.current.data).toBeUndefined();
  expect(fetchData).toHaveBeenCalledOnce();
  await act(async () => { next.resolve(0); await preload; });
  first.unmount();
  const late = pending<number>();
  fetchData.mockReturnValue(late.promise);
  const second = mount();
  expect(second.result.current).toMatchObject({ data: 0, loading: false, refreshing: true });
  await act(async () => late.resolve(4));
  expect(second.result.current.data).toBe(4);
});

it('restores filters only in this session and never lets another page or a late response overwrite a newer value', async () => {
  const old = pending<string>();
  const load = vi.fn().mockReturnValueOnce(old.promise).mockResolvedValue('after');
  const view = renderHook(() => {
    const [page, setPage] = usePageState('test.page', 1);
    return { ...useResource<string>(['assets', page], load), setPage };
  });
  act(() => invalidateResources(['assets']));
  await waitFor(() => expect(view.result.current.data).toBe('after'));
  await act(async () => old.resolve('before'));
  expect(view.result.current.data).toBe('after');
  act(() => view.result.current.setPage(3));
  view.unmount();
  expect(renderHook(() => usePageState('test.page', 1)).result.current[0]).toBe(3);
  act(() => resetResources());
  expect(renderHook(() => usePageState('test.page', 1)).result.current[0]).toBe(1);
  expect(readResource(['assets', 1])).toBeUndefined();
});

it('keeps unchanged rows across reordering, removes missing ones, and recovers online after a failed refresh', async () => {
  const rows = [{ id: 'a', n: 1 }, { id: 'b', n: 2 }, { id: 'c', n: 3 }];
  const load = vi.fn().mockResolvedValueOnce(rows).mockRejectedValueOnce(new Error('offline'))
    .mockResolvedValue([{ id: 'b', n: 2 }, { id: 'a', n: 4 }]);
  const view = renderHook(() => useResource<typeof rows>(['assets'], load));
  await waitFor(() => expect(view.result.current.data).toHaveLength(3));
  const before = view.result.current.data![1];
  await act(async () => view.result.current.refresh());
  expect(view.result.current.data).toHaveLength(3);
  expect(view.result.current.error?.message).toBe('offline');
  await act(async () => window.dispatchEvent(new Event('online')));
  expect(view.result.current.data).toEqual([{ id: 'b', n: 2 }, { id: 'a', n: 4 }]);
  expect(view.result.current.data![0]).toBe(before);
  expect(view.result.current.error).toBeNull();
});

it.each([
  ['TimeoutError', '读取超时，请检查网络连接后重试'],
  ['AbortError', '读取已取消，请重试'],
])('identifies %s without losing the last successful read or changing retry', async (name, message) => {
  const load = vi.fn().mockResolvedValueOnce(12)
    .mockRejectedValueOnce(new DOMException('signal timed out', name)).mockResolvedValueOnce(13);
  const view = renderHook(() => useResource<number>(['read-failure', name], load));
  await waitFor(() => expect(view.result.current.data).toBe(12));
  const updatedAt = view.result.current.updatedAt;
  await act(async () => view.result.current.refresh());
  expect(view.result.current).toMatchObject({ data: 12, updatedAt, refreshing: false });
  expect(view.result.current.error?.name).toBe(name);
  expect(view.result.current.error?.message).toBe(message);
  await act(async () => view.result.current.refresh());
  expect(view.result.current).toMatchObject({ data: 13, error: null });
  expect(load).toHaveBeenCalledTimes(3);
});

it('silently drops an aborted obsolete flight instead of reporting a timeout on the replacement', async () => {
  const load = vi.fn((signal: AbortSignal) => new Promise<number>((_, reject) => {
    signal.addEventListener('abort', () => reject(signal.reason), { once: true });
  })).mockResolvedValueOnce(1);
  const view = renderHook(() => useResource<number>(['replace-read'], load));
  await waitFor(() => expect(view.result.current.data).toBe(1));
  act(() => { void view.result.current.refresh(); });
  load.mockResolvedValueOnce(2);
  await act(async () => invalidateResources(['replace-read']));
  expect(load.mock.calls[1][0].aborted).toBe(true);
  expect(view.result.current).toMatchObject({ data: 2, error: null });
});

it('evicts inactive entries and never polls a hidden or unmounted region', async () => {
  for (let i = 0; i < 100; i++) await prefetchResource(['events', i], async () => i);
  expect(readResource(['events', 0])).toBeUndefined();
  expect(readResource(['events', 99])).toBe(99);
  vi.useFakeTimers();
  const load = vi.fn().mockResolvedValue(0);
  const view = renderHook(() => useResource(['poll'], load, { pollMs: 1000 }));
  vi.spyOn(document, 'hidden', 'get').mockReturnValue(true);
  await act(async () => vi.advanceTimersByTimeAsync(3000));
  view.unmount();
  await act(async () => vi.advanceTimersByTimeAsync(3000));
  expect(load).toHaveBeenCalledOnce();
});

it('checks active data before its deadline without extending the deadline on failure', async () => {
  vi.useFakeTimers();
  const load = vi.fn().mockResolvedValueOnce(7).mockRejectedValueOnce(new Error('unavailable'))
    .mockReturnValue(pending<number>().promise);
  const view = renderHook(() => useResource(['summary'], load, { maxAgeMs: 10_000 }));
  await act(async () => vi.advanceTimersByTimeAsync(9_500));
  expect(load).toHaveBeenCalledTimes(2);
  expect(view.result.current).toMatchObject({ data: 7, loading: false });
  await act(async () => vi.advanceTimersByTimeAsync(500));
  expect(view.result.current.data).toBeUndefined();
  expect(load).toHaveBeenCalledTimes(3);
});

it('suspends polling as soon as the returned list is no longer active', async () => {
  vi.useFakeTimers();
  const load = vi.fn().mockResolvedValueOnce(['active']).mockResolvedValue([]);
  const view = renderHook(() => useResource<string[]>(['history'], load, {
    pollMs: data => data?.length ? 1000 : 0,
  }));
  await act(async () => vi.advanceTimersByTimeAsync(0));
  await act(async () => vi.advanceTimersByTimeAsync(1000));
  expect(view.result.current.data).toEqual([]);
  await act(async () => vi.advanceTimersByTimeAsync(5000));
  expect(load).toHaveBeenCalledTimes(2);
});
