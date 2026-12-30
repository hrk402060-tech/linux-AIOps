import { act, renderHook, waitFor } from '@testing-library/react';
import { useState } from 'react';
import { afterEach, expect, it, vi } from 'vitest';
import { readResource } from './resourceStore';
import { usePagedResource } from './usePagedResource';

function pending() {
  let resolve!: (value: string) => void;
  const promise = new Promise<string>(done => { resolve = done; });
  return { promise, resolve };
}

afterEach(() => { vi.restoreAllMocks(); vi.useRealTimers(); });

it('applies a pending filter and the explicit page together, without reading the wrong page', async () => {
  const reply = pending();
  const read = vi.fn((filter: string, page: number) =>
    filter === 'typed' ? reply.promise : Promise.resolve(`${filter}:${page}`));
  const mount = (initial: string) => renderHook(() => {
    const [filter, setFilter] = useState(initial);
    const list = usePagedResource(['filtered', filter], page => read(filter, page),
      { volatile: false, pageStateKey: 'filtered:page' });
    return { ...list, setFilter };
  });
  const first = mount('original');
  await waitFor(() => expect(first.result.current.data).toBe('original:1'));
  act(() => {
    first.result.current.setFilter('typed');
    first.result.current.setPageForKey(2, ['filtered', 'typed']);
  });
  expect(first.result.current.data).toBeUndefined();
  expect(first.result.current.requestedPage).toBe(2);
  first.unmount();
  const second = mount('typed');
  await act(async () => reply.resolve('typed:2'));
  expect(second.result.current).toMatchObject({ page: 2, requestedPage: 2, data: 'typed:2' });
  expect(read.mock.calls).toEqual([['original', 1], ['typed', 2]]);
  act(() => second.result.current.setFilter('different'));
  await waitFor(() => expect(second.result.current.data).toBe('different:1'));
});

it('keeps only the displayed and latest requested pages, and discards both on close', async () => {
  const page2 = pending(), page3 = pending();
  const load = vi.fn<(page: number, signal: AbortSignal) => Promise<string>>()
    .mockResolvedValueOnce('first').mockReturnValueOnce(page2.promise).mockReturnValueOnce(page3.promise);
  const view = renderHook(() => usePagedResource(['history', 'A'], load));
  await waitFor(() => expect(view.result.current.data).toBe('first'));
  act(() => view.result.current.setPage(2));
  act(() => view.result.current.setPage(3));
  await act(async () => page2.resolve('late'));
  expect(load.mock.calls[1][1].aborted).toBe(true);
  expect(view.result.current).toMatchObject({ data: 'first', page: 1, requestedPage: 3, refreshing: true, loading: false });
  await act(async () => page3.resolve('third'));
  expect(view.result.current).toMatchObject({ data: 'third', page: 3, requestedPage: 3 });
  expect(readResource(['history', 'A', 1])).toBeUndefined();
  expect(load.mock.calls.map(([page]) => page)).toEqual([1, 2, 3]);
  await act(async () => view.unmount());
  expect(readResource(['history', 'A', 3])).toBeUndefined();
});

it.each([401, 403, 404, 410])('hides retained rows and pagination on HTTP %i', async status => {
  const load = vi.fn<() => Promise<string>>().mockResolvedValueOnce('first')
    .mockRejectedValueOnce(Object.assign(new Error('unavailable'), { status }))
    .mockReturnValue(pending().promise);
  const view = renderHook(() => usePagedResource(['history', 'A'], load));
  await waitFor(() => expect(view.result.current.data).toBe('first'));
  await act(async () => view.result.current.setPage(2));
  expect(view.result.current.data).toBeUndefined();
  expect(view.result.current.error).toMatchObject({ status });
  act(() => { void view.result.current.refresh(); });
  expect(view.result.current.data).toBeUndefined();
  expect(view.result.current.loading).toBe(true);
});

it('expires the retained result when offline and requests only the target page on reconnect', async () => {
  vi.useFakeTimers();
  const load = vi.fn<(page: number) => Promise<string>>()
    .mockResolvedValueOnce('first').mockReturnValueOnce(pending().promise).mockResolvedValue('second');
  const online = vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(true);
  const view = renderHook(() => usePagedResource(['history', 'A'], load, { maxAgeMs: 1000 }));
  await act(async () => vi.advanceTimersByTimeAsync(1));
  act(() => view.result.current.setPage(2));
  online.mockReturnValue(false);
  act(() => { window.dispatchEvent(new Event('offline')); });
  expect(view.result.current.data).toBe('first');
  await act(async () => vi.advanceTimersByTimeAsync(1000));
  expect(view.result.current.data).toBeUndefined();
  expect(view.result.current.error?.message).toContain('离线');
  online.mockReturnValue(true);
  await act(async () => { window.dispatchEvent(new Event('online')); });
  expect(view.result.current.data).toBe('second');
  expect(load.mock.calls.map(([page]) => page)).toEqual([1, 2, 2]);
});
