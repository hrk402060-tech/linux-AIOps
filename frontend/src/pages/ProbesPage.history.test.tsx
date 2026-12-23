import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { ConfigProvider } from 'antd';
import { afterEach, expect, it, vi } from 'vitest';
import type { AuthUser } from '../api/auth';
import { ProbesPage } from './ProbesPage';

const viewer: AuthUser = {
  id: 'viewer', username: 'viewer', display_name: null, role: 'auditor', enabled: true,
  permissions: ['probes:read'], must_change_password: false, created_at: '', last_login_at: null,
};
const probes = ['A', 'B'].map(id => ({
  id, name: `目标 ${id}`, status: 'active', service_name: '服务', asset_name: '主机', method: 'GET',
  expected_status: 200, url: 'http://192.0.2.1/', latest_run: null, current_status: 'unobserved',
}));
const rows = (id: string, label: string, total = 35) => Response.json({
  items: [{ id: label, probe_id: id, trace_id: label, status: 'healthy', checked_at: '2026-12-20T00:00:00Z',
    config_snapshot: { url: 'http://192.0.2.1/', method: 'GET', expected_status: 200 }, latency_ms: 1 }],
  total,
});
function pending() {
  let resolve!: (value: Response) => void;
  const promise = new Promise<Response>(accept => { resolve = accept; });
  return { promise, send: (response: Response) => act(async () => { resolve(response); }) };
}
function view(user: AuthUser = viewer) {
  return <ConfigProvider theme={{ token: { motion: false } }}><ProbesPage currentUser={user} /></ConfigProvider>;
}
function mount() {
  const getHistory = vi.fn<(url: string, signal: AbortSignal) => Promise<Response>>();
  vi.stubGlobal('fetch', (url: string, init: RequestInit) => url.includes('/runs?')
    ? getHistory(url, init.signal!)
    : Promise.resolve(Response.json({ items: probes, total: 2 })));
  return { ...render(view()), getHistory };
}
async function openHistory(id: string) {
  fireEvent.click(await screen.findByLabelText(`历史 目标 ${id}`));
  return screen.getByRole('dialog');
}
afterEach(() => vi.unstubAllGlobals());

it('retains rows and page until the requested page succeeds, merges clicks and retries only that page', async () => {
  const { getHistory } = mount();
  const slow = pending();
  getHistory.mockResolvedValueOnce(rows('A', 'first')).mockReturnValueOnce(slow.promise)
    .mockResolvedValueOnce(rows('A', 'second'));
  const drawer = await openHistory('A');
  await screen.findByText('trace: first');
  const next = within(drawer).getByText('2');
  fireEvent.click(next);
  fireEvent.click(next);
  expect(getHistory).toHaveBeenCalledTimes(2);
  expect(drawer).toHaveTextContent('trace: first');
  expect(drawer.querySelector('.ant-pagination-item-active')).toHaveTextContent('1');
  await slow.send(Response.json({ detail: 'private-error' }, { status: 503 }));
  expect(drawer).toHaveTextContent('trace: first');
  expect(drawer).toHaveTextContent('第 2 页');
  expect(drawer).toHaveTextContent('上次成功读取');
  expect(drawer).not.toHaveTextContent('private-error');
  fireEvent.click(within(drawer).getByText(/重\s*试/));
  await screen.findByText('trace: second');
  expect(drawer.querySelector('.ant-pagination-item-active')).toHaveTextContent('2');
  expect(getHistory.mock.calls.map(([url]) => url)).toEqual([
    '/api/v1/probes/A/runs?offset=0&limit=10', '/api/v1/probes/A/runs?offset=10&limit=10',
    '/api/v1/probes/A/runs?offset=10&limit=10',
  ]);
});

it('discards old target pagination, pending reads and late data on switch and close', async () => {
  const { getHistory } = mount();
  const old = pending(), current = pending();
  getHistory.mockResolvedValueOnce(rows('A', 'first')).mockReturnValueOnce(old.promise)
    .mockReturnValueOnce(current.promise);
  const drawer = await openHistory('A');
  await screen.findByText('trace: first');
  fireEvent.click(within(drawer).getByText('2'));
  fireEvent.click(screen.getByLabelText('历史 目标 B'));
  expect(drawer).toHaveTextContent('目标 B');
  expect(drawer.querySelector('.ant-pagination')).toBeNull();
  expect(drawer).not.toHaveTextContent('trace: first');
  await old.send(rows('A', 'late'));
  expect(getHistory.mock.calls[1][1].aborted).toBe(true);
  expect(drawer).not.toHaveTextContent('trace: late');
  fireEvent.click(drawer.querySelector('.ant-drawer-close')!);
  await current.send(rows('B', 'closed'));
  expect(getHistory.mock.calls[2][1].aborted).toBe(true);
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(screen.queryByText('trace: closed')).toBeNull();
});

it('clears the drawer immediately when permissions change while a page is loading', async () => {
  const { getHistory, rerender } = mount();
  const late = pending();
  getHistory.mockResolvedValueOnce(rows('A', 'first')).mockReturnValueOnce(late.promise);
  const drawer = await openHistory('A');
  await screen.findByText('trace: first');
  fireEvent.click(within(drawer).getByText('2'));
  rerender(view({ ...viewer, permissions: [], access_revision: 2 }));
  await late.send(rows('A', 'revoked'));
  expect(getHistory.mock.calls[1][1].aborted).toBe(true);
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(document.body).not.toHaveTextContent('trace:');
});

it('rejects evidence returned for another target, allows retry, and drops all rows on 403', async () => {
  const { getHistory } = mount();
  getHistory.mockResolvedValueOnce(rows('B', 'foreign')).mockResolvedValueOnce(rows('A', 'restored'))
    .mockResolvedValueOnce(Response.json({ detail: 'private-error' }, { status: 403 }));
  const drawer = await openHistory('A');
  fireEvent.click(await within(drawer).findByText(/重\s*试/));
  expect(drawer).not.toHaveTextContent('trace: foreign');
  await screen.findByText('trace: restored');
  await act(async () => { fireEvent.click(within(drawer).getByText('2')); });
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(document.body).not.toHaveTextContent(/trace: restored|private-error/);
});
