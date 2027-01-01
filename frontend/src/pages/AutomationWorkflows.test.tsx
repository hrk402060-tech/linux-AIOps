import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { ConfigProvider } from 'antd';
import { beforeEach, expect, it, vi } from 'vitest';
import type { AuthUser } from '../api/auth';
import { AutomationPage } from './AutomationPage';

vi.setConfig({ testTimeout: 20000 });
const root = '/api/v1/automation-workflows';
const admin: AuthUser = { id: 'admin', username: 'admin', role: 'admin', enabled: true, must_change_password: false,
  display_name: null, last_login_at: null, created_at: '', access_revision: 1 };
const record = {
  id: 'demo', name: '综合站例行核验', version: 2,
  steps: [{ id: 'a', label: '值班确认', kind: 'manual', depends_on: [] },
    { id: 'b', label: '调度复查', kind: 'health', depends_on: ['a'] }],
  run: { number: 2, status: 'waiting', states: { a: 'ready', b: 'blocked' }, events: [] },
};
const list = { total: 1, items: [{ id: record.id, name: record.name, status: 'waiting' }] };
const result = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status });
const page = (user = admin) => <ConfigProvider theme={{ token: { motion: false } }}>
  <AutomationPage currentUser={user} onNavigate={vi.fn()} />
</ConfigProvider>;
const open = () => fireEvent.click(screen.getByLabelText('流程编排'));
const visible = (text: string | RegExp) =>
  waitFor(() => expect(screen.getByText(text)).toBeVisible(), { timeout: 5000 });

beforeEach(() => {
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) =>
    result(String(input).startsWith(root) ? String(input).endsWith('/demo') ? record : list : [])));
});

it('loads on demand, clears drafts and results on revocation, and gates the launcher', async () => {
  const view = render(page());
  expect(vi.mocked(fetch).mock.calls.some(([url]) => String(url).startsWith(root))).toBe(false);
  open();
  await visible('值班确认');
  view.rerender(page({ ...admin, role: 'operator' }));
  expect(screen.queryByLabelText('流程编排')).toBeNull();
  expect(screen.queryByText('值班确认')).toBeNull();
});

it('edits a visible graph and rejects cycles before submitting', async () => {
  render(page());
  open();
  await visible('值班确认');
  fireEvent.click(screen.getByLabelText('新建流程'));
  fireEvent.change(screen.getByLabelText('流程名称'), { target: { value: '发布准备' } });
  expect(screen.getByLabelText('任务依赖图').querySelectorAll('[data-edge]')).toHaveLength(1);
  fireEvent.click(screen.getByLabelText('编辑步骤 1'));
  fireEvent.click(screen.getByLabelText('前置步骤 2'));
  expect(screen.getByText(/循环依赖/)).toBeVisible();
  expect(screen.getByLabelText('保存流程')).toBeDisabled();
  expect(vi.mocked(fetch).mock.calls.every(([, init]) => !init?.method || init.method === 'GET')).toBe(true);
});

it('cancels a slow read across identities, ignores the late result, and waits for a confirmed zero', async () => {
  let finish!: (value: Response) => void;
  let signal: AbortSignal | null | undefined;
  const slow = new Promise<Response>(resolve => { finish = resolve; });
  vi.mocked(fetch).mockImplementation(async (url, init) => {
    if (!String(url).startsWith(root)) return result([]);
    if (!signal) { signal = init?.signal; return slow; }
    return result({ items: [], total: 0 });
  });
  const view = render(page());
  open();
  await waitFor(() => expect(signal).toBeTruthy());
  expect(screen.queryByText('暂无流程')).toBeNull();
  view.rerender(page({ ...admin, id: 'another-admin' }));
  await waitFor(() => expect(signal?.aborted).toBe(true));
  open();
  await visible('暂无流程');
  await act(async () => finish(result(list)));
  expect(screen.queryByText(record.name)).toBeNull();
});

it('retains details on temporary failure, restores on retry, and purges on 403', async () => {
  const base = vi.mocked(fetch).getMockImplementation()!;
  let status = 200;
  vi.mocked(fetch).mockImplementation((url, init) => String(url).endsWith('/demo') && status !== 200
    ? Promise.resolve(result({ detail: '核对失败' }, status)) : base(url, init));
  render(page());
  open();
  await visible('核验通过');
  const action = screen.getByText('核验通过');
  status = 503;
  fireEvent.click(screen.getByLabelText('刷新流程'));
  expect(await screen.findByText(/流程上次成功读取/)).toBeVisible();
  expect(action.closest('button')).toBeDisabled();
  status = 200;
  fireEvent.click(screen.getByText(/重\s*试/));
  await waitFor(() => expect(action.closest('button')).toBeEnabled());
  status = 403;
  fireEvent.click(screen.getByLabelText('刷新流程'));
  await waitFor(() => expect(screen.queryByText('值班确认')).toBeNull());
  expect(screen.queryByLabelText('新建流程')).toBeNull();
});

it('posts the exact step and version once and displays the confirmed result', async () => {
  const base = vi.mocked(fetch).getMockImplementation()!;
  const finished = { ...record, version: 3,
    run: { ...record.run, states: { a: 'passed', b: 'passed' }, status: 'completed' } };
  let complete = false;
  vi.mocked(fetch).mockImplementation(async (url, init) => {
    if (init?.method === 'POST') { complete = true; return result(finished); }
    if (complete && String(url).endsWith('/demo')) return result(finished);
    return base(url, init);
  });
  render(page());
  open();
  await visible('核验通过');
  fireEvent.click(screen.getByText('核验通过'));
  expect(await screen.findByText(/第 2 次 · 已完成/)).toBeVisible();
  const changes = vi.mocked(fetch).mock.calls.filter(([, init]) => init?.method === 'POST');
  expect(changes).toHaveLength(1);
  expect(changes[0][0]).toBe(`${root}/demo/commands`);
  expect(JSON.parse(String(changes[0][1]?.body))).toEqual({ version: 2, action: 'confirm', step_id: 'a' });
});

it('keeps the draft after a failed refresh, disables saving and allows cancellation', async () => {
  const base = vi.mocked(fetch).getMockImplementation()!;
  render(page());
  open();
  await visible('值班确认');
  fireEvent.click(screen.getByLabelText('新建流程'));
  fireEvent.change(screen.getByLabelText('流程名称'), { target: { value: '发布核验' } });
  vi.mocked(fetch).mockImplementation(async (url, init) => String(url).startsWith(root)
    ? result({ detail: '刷新失败' }, 503) : base(url, init));
  fireEvent.click(screen.getByLabelText('刷新流程'));
  await visible('刷新失败');
  expect(screen.getByLabelText('流程名称')).toHaveValue('发布核验');
  expect(screen.getByLabelText('保存流程')).toBeDisabled();
  fireEvent.click(screen.getByText(/取\s*消/));
  expect(screen.queryByLabelText('流程名称')).toBeNull();
});

it('shows earlier runs without actions, and comes back to the current review', async () => {
  const base = vi.mocked(fetch).getMockImplementation()!;
  vi.mocked(fetch).mockImplementation(async (url, init) => String(url).endsWith('/runs/1') ? result({
    ...record.run, number: 1, status: 'completed', states: { a: 'passed', b: 'passed' },
    events: [{ step_id: 'a', passed: true, actor: 'admin', at: '2026-12-01T12:00:00Z', message: '上次值班通过' }],
  }) : base(url, init));
  render(page());
  open();
  await visible('核验通过');
  fireEvent.click(document.querySelector('.wf-run .ant-pagination-prev')!);
  await visible(/上次值班通过/);
  expect(screen.queryByText('核验通过')).toBeNull();
  expect(screen.queryByText('启动流程')).toBeNull();
  fireEvent.click(document.querySelector('.wf-run .ant-pagination-next')!);
  await visible('核验通过');
  expect(screen.queryByText(/上次值班通过/)).toBeNull();
});
