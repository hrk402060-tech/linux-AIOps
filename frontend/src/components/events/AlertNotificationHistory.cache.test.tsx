import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { ConfigProvider } from 'antd';
import { afterEach, expect, it, vi } from 'vitest';
import { AlertNotificationHistory } from './AlertNotificationHistory';

const data = (title: string, alertId = 'one', total = 50) => ({
  total, items: [{
    id: title, alert_id: alertId, title, kind: 'alert_received', status: 'sent', attempts: 1, max_attempts: 3,
    recipients: ['qa@example.test'], created_at: '2026-12-31T01:23:00Z', sent_at: '2026-12-31T01:23:02Z',
  }],
});
const response = (body: unknown, status = 200) => ({ status, ok: status === 200, json: async () => body });
function pending() {
  let finish!: (r: ReturnType<typeof response>) => void;
  const promise = new Promise<ReturnType<typeof response>>(resolve => { finish = resolve; });
  return { finish, promise };
}
function history(id = 'user1', alertId?: string, permissions?: string[]) {
  const currentUser = { id, role: 'operator' as const, permissions };
  return <ConfigProvider theme={{ token: { motion: false } }}>
    <AlertNotificationHistory currentUser={currentUser} alertId={alertId} />
  </ConfigProvider>;
}
const refresh = () => fireEvent.click(screen.getByRole('button', { name: '刷新通知记录' }));
afterEach(() => vi.unstubAllGlobals());

it('keeps the record and its details during a failed refresh without authorizing writes', async () => {
  const read = pending();
  const fetch = vi.fn().mockResolvedValueOnce(response(data('daily'))).mockReturnValueOnce(read.promise)
    .mockResolvedValue(response(data('newer')));
  vi.stubGlobal('fetch', fetch);
  render(history());
  fireEvent.click(await screen.findByRole('button', { name: '查看通知详情 daily' }));
  refresh();
  await act(async () => read.finish(response({ detail: '刷新暂时失败' }, 503)));
  expect(screen.getByText('刷新暂时失败')).toBeVisible();
  expect(screen.getByRole('button', { name: '收起通知详情 daily' })).toBeEnabled();
  expect(screen.getByRole('button', { name: '确认已查看通知 daily' })).toBeDisabled();
  expect(screen.getByText(/上次成功读取/)).toBeVisible();
  refresh();
  await screen.findByText('newer');
  expect(fetch).toHaveBeenCalledTimes(3);
});

it('keeps page two on re-entry, renders before the next GET and checks before writes', async () => {
  const read = pending();
  const fetch = vi.fn().mockResolvedValueOnce(response(data('first'))).mockResolvedValueOnce(response(data('second')))
    .mockReturnValue(read.promise);
  vi.stubGlobal('fetch', fetch);
  const { unmount } = render(history());
  await screen.findByText('first');
  fireEvent.click(screen.getByTitle('2'));
  await screen.findByText('second');
  unmount();
  render(history());
  expect(screen.getByText('second')).toBeVisible();
  expect(screen.getByRole('button', { name: '确认已查看通知 second' })).toBeDisabled();
  expect(fetch.mock.calls.at(-1)?.[0]).toContain('offset=20');
  await act(async () => read.finish(response(data('current'))));
  expect(screen.getByRole('button', { name: '确认已查看通知 current' })).toBeEnabled();
});

it('keeps the displayed page navigable during rapid paging and rejects late rows', async () => {
  const read = pending();
  const fetch = vi.fn().mockResolvedValueOnce(response(data('first'))).mockReturnValueOnce(read.promise)
    .mockResolvedValue(response(data('last')));
  vi.stubGlobal('fetch', fetch);
  render(history());
  await screen.findByText('first');
  fireEvent.click(screen.getByTitle('2'));
  expect(screen.getByText('first')).toBeVisible();
  expect(screen.getByRole('button', { name: '确认已查看通知 first' })).toBeDisabled();
  fireEvent.click(screen.getByTitle('3'));
  await screen.findByText('last');
  await act(async () => read.finish(response(data('second'))));
  expect(screen.queryByText('second')).toBeNull();
  expect(screen.getByText('last')).toBeVisible();
});

it('discards prior rows and open confirmations across accounts and permissions', async () => {
  const read = pending();
  const fetch = vi.fn().mockResolvedValueOnce(response(data('previous'))).mockReturnValueOnce(read.promise);
  vi.stubGlobal('fetch', fetch);
  const { rerender } = render(history());
  fireEvent.click(await screen.findByRole('button', { name: '确认已查看通知 previous' }));
  rerender(history('user2'));
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(screen.queryByText('previous')).toBeNull();
  await act(async () => read.finish(response(data('current'))));
  await screen.findByText('current');
  rerender(history('user2', undefined, []));
  expect(screen.queryByText('current')).toBeNull();
  expect(fetch).toHaveBeenCalledTimes(2);
});

it('removes revoked rows and open confirmations after a 403 and does not recover them on error', async () => {
  const fetch = vi.fn().mockResolvedValueOnce(response(data('removed')))
    .mockResolvedValueOnce(response({ detail: '不再允许查看' }, 403))
    .mockResolvedValue(response({ detail: '服务繁忙' }, 503));
  vi.stubGlobal('fetch', fetch);
  render(history());
  fireEvent.click(await screen.findByRole('button', { name: '确认已查看通知 removed' }));
  refresh();
  await screen.findByText('不再允许查看');
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  refresh();
  await screen.findByText('服务繁忙');
  expect(screen.queryByText('removed')).toBeNull();
});

it('deduplicates concurrent reads within one scope without showing a false initial empty state', async () => {
  const read = pending();
  const fetch = vi.fn().mockReturnValue(read.promise);
  vi.stubGlobal('fetch', fetch);
  render(<>{history('user1', 'one')}{history('user1', 'one')}</>);
  expect(screen.queryAllByText('暂无通知记录')).toHaveLength(0);
  expect(fetch).toHaveBeenCalledTimes(1);
  await act(async () => read.finish(response({ items: [] })));
  expect(screen.getAllByText('暂无通知记录')).toHaveLength(2);
});

it.each([0, 1])('keeps the same confirmed record consistent from entry %i', async index => {
  const initial = data('both', 'one', 1);
  const confirmed = { ...initial.items[0], acknowledged_by: '操作员甲', acknowledged_at: '2026-12-31T02:00:00Z' };
  const fetch = vi.fn((_url: string, init?: RequestInit) =>
    Promise.resolve(response(init?.method === 'POST' ? confirmed : initial)));
  vi.stubGlobal('fetch', fetch);
  render(<>{history()}{history('user1', 'one')}</>);
  await waitFor(() => expect(screen.getAllByText('both')).toHaveLength(2), { timeout: 5000 });
  fireEvent.click(screen.getAllByRole('button', { name: '确认已查看通知 both' })[index]);
  fireEvent.click(await screen.findByRole('button', { name: '确认已查看' }));
  await waitFor(() => expect(screen.getAllByText('操作员甲')).toHaveLength(2), { timeout: 4000 });
  expect(fetch).toHaveBeenCalledTimes(3);
  expect(fetch.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(1);
}, 20_000);
