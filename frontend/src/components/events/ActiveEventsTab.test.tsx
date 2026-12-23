import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { ActiveEventsTab } from './ActiveEventsTab';
import type { SecurityEvent } from '../../api/events';

const row: SecurityEvent = {
  id: 'knowledge:1', source: 'knowledge', title: '知识库同步失败', severity: 'high',
  asset_id: null, asset_name: '平台', status: 'open', recovered: false, occurred_at: '2026-12-01T03:00:00Z',
};
const events = [row, { ...row, id: 'knowledge:2', occurred_at: '2026-12-01T02:00:00Z' }];
const response = (body: unknown) => Promise.resolve({ ok: true, json: async () => body });
function setup(items = events, role: 'admin' | 'auditor' | 'operator' = 'admin', permissions?: string[]) {
  const request = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input);
    if (path.includes('/assets')) return response([]);
    if (path.includes('/monitoring/overview')) return response({ assets: [] });
    if (path.endsWith('/audit')) return response([]);
    if (init?.method === 'POST') return response({ status: 'acknowledged' });
    return response({ items, total: 272 });
  });
  vi.stubGlobal('fetch', request);
  render(<ActiveEventsTab currentUser={{ role, permissions }} />);
  return request;
}
afterEach(() => vi.unstubAllGlobals());

it('groups only equivalent records on the current page and targets the exact child on submit', async () => {
  const request = setup([...events, ...[
    { source: 'alert' }, { asset_id: 'other' }, { status: 'closed' }, { severity: 'critical' }, { recovered: true },
  ].map((change, i) => ({ ...row, ...change, id: `item-${i}` }))]);
  const group = await screen.findByRole('button', { name: /展开.*知识库同步失败/ });
  expect(group).toHaveTextContent('本页同类 2 条');
  expect(screen.getByText('共 272 条事件')).toBeInTheDocument();
  expect(screen.getByText('告警记录')).toBeInTheDocument();
  expect(screen.getAllByRole('button', { name: /处置 知识库同步失败/ })).toHaveLength(5);
  fireEvent.click(group);
  expect(group).toHaveAttribute('aria-expanded', 'true');
  fireEvent.click(screen.getAllByRole('button', { name: /处置 知识库同步失败/ })[1]);
  const dialog = within(screen.getByRole('dialog', { name: '事件处置' }));
  const submit = dialog.getByRole('button', { name: /确\s*定/ });
  expect(submit).toBeDisabled();
  fireEvent.change(dialog.getByLabelText('处置原因'), { target: { value: '人工复核' } });
  fireEvent.click(submit);
  await waitFor(() => expect(request.mock.calls.filter(([, init]) => init?.method === 'POST')
    .map(([url]) => url)).toEqual(['/api/v1/events/knowledge%3A2/disposition']));
});

it('hides write controls for an operator with only a read grant', async () => {
  setup([row], 'operator', ['alerts:read']);
  await screen.findByText(row.title);
  expect(screen.queryByRole('button', { name: /处置 / })).toBeNull();
  expect(screen.queryByText('告警策略')).toBeNull();
});

it('returns to the last valid page when a filtered list shrinks', async () => {
  const request = setup([row]);
  await screen.findByText(row.title);
  request.mockResolvedValueOnce(await response({ items: [{ ...row, title: '末页事件' }], total: 21 }));
  fireEvent.click(screen.getByText('2'));
  await screen.findByText('末页事件');
  request.mockResolvedValueOnce(await response({ items: [], total: 20 }))
    .mockResolvedValueOnce(await response({ items: [row], total: 20 }));
  fireEvent.click(screen.getByRole('button', { name: '刷新事件' }));
  expect(await screen.findByText(row.title)).toBeInTheDocument();
  expect(screen.getByText('共 20 条事件')).toBeInTheDocument();
  expect(String(request.mock.calls.at(-1)?.[0])).toMatch(/page=1\b/);
});

it('preserves the full list view across a refresh', async () => {
  setup();
  fireEvent.click(await screen.findByRole('button', { name: '逐条显示' }));
  expect(screen.getAllByText(row.title)).toHaveLength(2);
  fireEvent.click(screen.getByRole('button', { name: '刷新事件' }));
  expect(await screen.findByRole('button', { name: '折叠同类' })).toBeInTheDocument();
  expect(screen.getAllByText(row.title)).toHaveLength(2);
});

it('keeps per-record history available to auditors without any disposition buttons', async () => {
  const request = setup(events, 'auditor');
  const toggle = await screen.findByRole('button', { name: /展开.*知识库同步失败/ });
  fireEvent.click(toggle);
  expect(screen.queryByRole('button', { name: /处置 / })).toBeNull();
  expect(screen.queryByText('告警策略')).toBeNull();
  fireEvent.click(screen.getAllByRole('button', { name: /审计 知识库同步失败/ })[1]);
  await screen.findByText('事件处置记录');
  expect(request.mock.calls.some(([url]) => String(url).endsWith('knowledge%3A2/audit'))).toBe(true);
});

it('keeps a failed disposition history open and retries only the requested event', async () => {
  const request = setup([row], 'auditor');
  const open = await screen.findByLabelText(`审计 ${row.title}`);
  request.mockResolvedValueOnce({ ok: false, json: async () => ({}) })
    .mockResolvedValueOnce(await response([{ status: 'closed', reason: '现场已核验', operator: 'ops', created_at: row.occurred_at }]));
  fireEvent.click(open);
  const retry = await screen.findByText(/重\s*试/, { selector: 'button span' });
  expect(screen.getByText('事件处置记录')).toBeVisible();
  fireEvent.click(retry);
  expect(await screen.findByText('现场已核验')).toBeVisible();
  const path = '/api/v1/events/knowledge%3A1/audit';
  expect(request.mock.calls.slice(-2).map(([url]) => url)).toEqual([path, path]);
});

it('retains known events on a temporary failure and supports a clean retry', async () => {
  const request = setup([row]);
  await screen.findByText(row.title);
  request.mockResolvedValueOnce({ ok: false, json: async () => ({}) });
  fireEvent.click(screen.getByRole('button', { name: '刷新事件' }));
  const retry = await screen.findByRole('button', { name: /重\s*试/ });
  expect(screen.queryByText('暂无事件')).toBeNull();
  expect(screen.getByText(row.title)).toBeVisible();
  fireEvent.click(retry);
  await waitFor(() => expect(retry).not.toBeInTheDocument());
  expect(screen.getByText(row.title)).toBeInTheDocument();
});

it('restores the same list view on return and leaves expanded groups mounted during background refresh', async () => {
  const request = vi.fn((input: RequestInfo | URL) => String(input).includes('/events?')
    ? response({ items: events, total: 2 }) : response(String(input).includes('/monitoring/') ? { assets: [] } : []));
  vi.stubGlobal('fetch', request);
  const tab = <ActiveEventsTab currentUser={{ role: 'auditor' }} />;
  const first = render(tab);
  fireEvent.click(await screen.findByRole('button', { name: '逐条显示' }));
  first.unmount();
  render(tab);
  expect(screen.getAllByText(row.title)).toHaveLength(2);
  expect(request.mock.calls.filter(([url]) => String(url).includes('/events?'))).toHaveLength(1);
  fireEvent.click(screen.getByRole('button', { name: '折叠同类' }));
  const toggle = screen.getByRole('button', { name: /展开.*知识库同步失败/ });
  fireEvent.click(toggle);
  fireEvent.click(screen.getByRole('button', { name: '刷新事件' }));
  expect(toggle).toBeVisible();
  await waitFor(() => expect(screen.getByRole('button', { name: '刷新事件' })).not.toHaveClass('ant-btn-loading'));
  expect(toggle).toHaveAttribute('aria-expanded', 'true');
  expect(request.mock.calls.some(([url]) => String(url).includes('/monitoring/overview'))).toBe(false);
});
