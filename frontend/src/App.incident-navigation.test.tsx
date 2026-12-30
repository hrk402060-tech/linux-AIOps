import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { ConfigProvider } from 'antd';
import { afterEach, expect, it, vi } from 'vitest';
import App from './App';
import type { Incident } from './api/incidents';
import { admin } from './test/cmdbFixtures';
import { dashboardFixture } from './test/dashboardFixture';
import { defaultPlatformPreferences } from './utils/platformPreferences';

vi.mock('./pages/PlatformSettingsPage', () => ({
  PlatformSettingsPage: ({ onBack }: { onBack: () => void }) => <button onClick={onBack}>返回工作台</button>,
}));

const incident: Incident = {
  id: 'case-01', asset_id: 'node-1', title: 'QA case 01', description: '目标详情', severity: 'high',
  status: 'open', created_at: '2026-12-01T00:00:00Z', asset_name: '服务器', operator: 'admin',
  alert_id: null, task_id: null,
};
const other = { ...incident, id: 'case-23', title: 'QA case 23', description: '原筛选结果' };
const todo = { ...incident, target: 'incidents', kind: 'incident', detail: '服务器', occurred_at: incident.created_at };
const snapshot = { ...dashboardFixture, attention_items: [todo], attention_total: 1 };
const detailUrl = '/api/v1/incidents/case-01';

function pending() {
  let send!: (response: Response) => void;
  const promise = new Promise<Response>(resolve => { send = resolve; });
  return { promise, resolve: (data: unknown) => act(async () => { send(Response.json(data)); }) };
}

function setup(options: { list?: Promise<Response>; detail?: Promise<Response>; restricted?: boolean } = {}) {
  const requests: string[] = [];
  vi.stubGlobal('fetch', async (path: string): Promise<Response> => {
    const url = new URL(path, window.location.origin);
    requests.push(path);
    if (path === '/api/v1/auth/me') return Response.json(options.restricted
      ? { ...admin, role: 'operator', permissions: ['dashboard:read'] } : admin);
    if (path === '/api/v1/system/preferences') return Response.json(defaultPlatformPreferences);
    if (url.pathname === '/api/v1/dashboard') return Response.json(snapshot);
    if (url.pathname === '/api/v1/dashboard/attention') return Response.json({ items: [todo], total: 1 });
    if (url.pathname === '/api/v1/incidents') return options.list ?? Response.json({ items: [other], total: 23 });
    if (path === detailUrl) return options.detail ?? Response.json(incident);
    if (path === '/api/v1/incidents/case-23') return Response.json(other);
    if (path.endsWith('/timeline')) return Response.json([]);
    return Response.json({}, { status: 404 });
  });
  render(<ConfigProvider theme={{ token: { motion: false } }}><App /></ConfigProvider>);
  return requests;
}

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
  window.history.replaceState({}, '', '/');
});

it('opens the selected dashboard incident without replacing the saved filters or page', async () => {
  window.history.replaceState({}, '', '/?page=incidents');
  const requests = setup();
  const search = await screen.findByLabelText('搜索故障');
  fireEvent.change(search, { target: { value: other.title } });
  fireEvent.keyDown(search, { key: 'Enter', code: 'Enter', keyCode: 13 });
  await screen.findByLabelText('查看 QA case 23 详情');
  fireEvent.click(screen.getByTitle('2'));
  await waitFor(() => expect(requests.some(url => url.includes('query=QA+case+23') && url.includes('offset=20'))).toBe(true));
  fireEvent.click(screen.getByText('工作台', { selector: 'button span' }));
  fireEvent.click(within(screen.getByLabelText('主导航')).getByText('综合总览'));
  fireEvent.click(await screen.findByText(incident.title));
  const drawer = await screen.findByRole('dialog');
  expect(await within(drawer).findByText(incident.description)).toBeVisible();
  expect(requests.filter(url => url === detailUrl)).toHaveLength(1);
  fireEvent.click(drawer.querySelector('button.ant-drawer-close')!);
  expect(screen.getByLabelText('搜索故障')).toHaveValue(other.title);
  expect(screen.getByTitle('2')).toHaveClass('ant-pagination-item-active');
  expect(screen.getByLabelText('查看 QA case 23 详情')).toBeVisible();
  fireEvent.click(screen.getByLabelText('打开系统设置'));
  fireEvent.click(await screen.findByText('返回工作台'));
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(screen.getByLabelText('搜索故障')).toHaveValue(other.title);
  expect(requests.filter(url => url === detailUrl)).toHaveLength(1);
}, 20_000);

it('opens the incident from all todos while the list is still pending', async () => {
  const list = pending();
  const requests = setup({ list: list.promise });
  fireEvent.click(await screen.findByText('查看全部'));
  const all = await screen.findByRole('dialog');
  fireEvent.click(await within(all).findByText(incident.title));
  expect(await screen.findByText(incident.description)).toBeVisible();
  expect(requests).toContain(detailUrl);
  await list.resolve({ items: [other], total: 1 });
  expect(screen.getByText(incident.description)).toBeVisible();
}, 15_000);

it('honors the explicit dashboard preview until its incident is selected', async () => {
  localStorage.setItem(`sentinel_navigation:${admin.id}`, JSON.stringify({ activePage: 'incidents' }));
  window.history.replaceState({}, '', '/?view=dashboard-preview&tag=keep');
  setup();
  fireEvent.click(await screen.findByText(incident.title));
  expect(await screen.findByText(incident.description)).toBeVisible();
  expect(window.location.search).toBe('?tag=keep');
}, 15_000);

it('rejects an incident response associated with another asset before requesting its history', async () => {
  const detail = Promise.resolve(Response.json({ ...incident, asset_id: 'wrong-asset' }));
  const requests = setup({ detail });
  fireEvent.click(await screen.findByText(incident.title));
  await screen.findByText('详情与当前故障不匹配。');
  expect(screen.queryByText(incident.description)).toBeNull();
  expect(requests.filter(path => path.startsWith(`${detailUrl}/`))).toEqual([]);
}, 15_000);

it('ignores the late response of a closed dashboard target after opening a different incident', async () => {
  const detail = pending();
  const requests = setup({ detail: detail.promise });
  fireEvent.click(await screen.findByText(incident.title));
  const drawer = await screen.findByRole('dialog');
  expect(requests).toContain(detailUrl);
  fireEvent.click(drawer.querySelector('button.ant-drawer-close')!);
  fireEvent.click(await screen.findByLabelText('查看 QA case 23 详情'));
  expect(await within(screen.getByRole('dialog')).findByText(other.description)).toBeVisible();
  await detail.resolve(incident);
  expect(screen.queryByText(incident.description)).toBeNull();
  expect(within(screen.getByRole('dialog')).getByText(other.description)).toBeVisible();
}, 15_000);

it.each([403, 404, 410])('does not expose a rejected target or its subresources after HTTP %i', async status => {
  const detail = Promise.resolve(Response.json({ detail: '私有错误' }, { status }));
  const requests = setup({ detail });
  fireEvent.click(await screen.findByText(incident.title));
  await screen.findByText(status === 403 ? '无权读取故障数据' : '该故障已不存在或不可访问。');
  expect(screen.queryByText(/私有错误|QA case 01|目标详情/)).toBeNull();
  expect(requests.filter(path => path.startsWith(`${detailUrl}/`))).toEqual([]);
}, 15_000);

it('does not link to incident data without the read grant', async () => {
  const requests = setup({ restricted: true });
  const row = await screen.findByText(incident.title);
  expect(row.closest('button')).toBeNull();
  fireEvent.click(row);
  expect(requests.some(url => url.startsWith('/api/v1/incidents'))).toBe(false);
});
