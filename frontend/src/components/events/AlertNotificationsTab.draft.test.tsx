import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { ConfigProvider } from 'antd';
import { afterEach, expect, it, vi } from 'vitest';
import { ResourceVisibility } from '../../hooks/useResource';
import { resetResources } from '../../hooks/resourceStore';
import { AlertNotificationsTab } from './AlertNotificationsTab';

const source = {
  configured: true, enabled: true, host: 'one.example.test', port: 587, security: 'starttls', username: '',
  sender: 'notify@example.test', recipients: ['admin@example.test'], password_configured: true,
  updated_at: '2026-12-31T01:00:00Z', revision: 'first',
};
const newer = { ...source, host: 'two.example.test', updated_at: '2026-12-31T01:12:00Z', revision: 'second' };
const result = (body: unknown, status = 200) => ({ ok: status < 400, status, json: async () => body });
function pending() {
  let finish!: (value: ReturnType<typeof result>) => void;
  const promise = new Promise<ReturnType<typeof result>>(resolve => { finish = resolve; });
  return { finish, promise };
}
function mock() {
  const load = vi.fn((_init?: RequestInit) => Promise.resolve(result(source)));
  const save = vi.fn((_init?: RequestInit) => Promise.resolve(result(source)));
  const history = vi.fn(() => Promise.resolve(result({ items: [], total: 0 })));
  vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => {
    if (url.startsWith('/api/v1/alert-notifications?')) return history();
    if (url !== '/api/v1/alert-notification-config') throw new Error('unexpected endpoint');
    return init?.method === 'PATCH' ? save(init) : load(init);
  }));
  return { load, save, history };
}
const admin = { id: 'first', role: 'admin' as const };
function page(currentUser: { id: string; role: 'admin' | 'operator'; permissions?: string[]; access_revision?: number } = admin,
  visible = true) {
  return <ConfigProvider theme={{ token: { motion: false } }}>
    <ResourceVisibility.Provider value={visible}><AlertNotificationsTab currentUser={currentUser} /></ResourceVisibility.Provider>
  </ConfigProvider>;
}
const host = () => screen.getByLabelText('SMTP 服务器');
const saveButton = () => screen.getByText('保存通知配置').closest('button')!;
const reload = () => fireEvent.click(screen.getByLabelText('刷新通知配置'));
const expectHost = (name = source.host) => waitFor(() => expect(host()).toHaveValue(name), { timeout: 6000 });
const setupDraft = async () => {
  await expectHost();
  fireEvent.change(host(), { target: { value: 'draft.example.test' } });
  fireEvent.change(screen.getByLabelText('SMTP 密码'), { target: { value: 'test-only' } });
};
afterEach(() => vi.unstubAllGlobals());

it('does not prefetch hidden settings and leaves history usable during a slow first read and retry', async () => {
  const { load, save } = mock();
  const request = pending();
  load.mockReturnValueOnce(request.promise);
  const { rerender } = render(page(admin, false));
  expect(load).not.toHaveBeenCalled();
  rerender(page());
  await screen.findByText('暂无通知记录');
  expect(screen.queryByText('未配置')).toBeNull();
  expect(screen.queryByLabelText('SMTP 服务器')).toBeNull();
  await act(async () => request.finish(result({ detail: '配置读取失败' }, 503)));
  expect(screen.getByText('配置读取失败')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: /重\s*试|重新加载/ }));
  await expectHost();
  expect(load).toHaveBeenCalledTimes(2);
  expect(save).not.toHaveBeenCalled();
}, 18000);

it('never reuses a same-role configuration or unfinished input on another account', async () => {
  const { load } = mock();
  const request = pending();
  const { rerender } = render(page());
  await setupDraft();
  load.mockReturnValueOnce(request.promise);
  rerender(page({ ...admin, id: 'second' }));
  expect(screen.queryByLabelText('SMTP 密码')).toBeNull();
  expect(screen.queryByDisplayValue('draft.example.test')).toBeNull();
  await act(async () => request.finish(result(newer)));
  await expectHost(newer.host);
  expect(screen.getByLabelText('SMTP 密码')).toHaveValue('');
  rerender(page({ ...admin, id: 'second', role: 'operator', permissions: [] }));
  expect(screen.queryByText(newer.host)).toBeNull();
  expect(screen.queryByText('通知发送记录')).toBeNull();
  expect(load).toHaveBeenCalledTimes(2);
}, 18000);

it('cancels an obsolete read and ignores the late result when the access revision changes', async () => {
  const { load } = mock();
  const request = pending();
  load.mockReturnValueOnce(request.promise).mockResolvedValueOnce(result(newer));
  const { rerender } = render(page({ ...admin, access_revision: 1 }));
  const signal = load.mock.calls[0][0]?.signal;
  rerender(page({ ...admin, access_revision: 2 }));
  await act(async () => request.finish(result(source)));
  expect(signal?.aborted).toBe(true);
  await expectHost(newer.host);
}, 18000);

it('retains pending edits through a temporary failure and blocks a stale write after remote changes', async () => {
  const { load, save } = mock();
  const request = pending();
  render(page());
  await setupDraft();
  load.mockReturnValueOnce(request.promise).mockResolvedValueOnce(result(newer));
  reload();
  expect(host()).toHaveValue('draft.example.test');
  expect(host()).toBeEnabled();
  expect(saveButton()).toBeDisabled();
  await act(async () => request.finish(result({ detail: '暂时无法读取' }, 503)));
  expect(screen.getByText('暂时无法读取')).toBeVisible();
  expect(screen.getByLabelText('SMTP 密码')).toHaveValue('test-only');
  expect(saveButton()).toBeDisabled();
  reload();
  await screen.findByText(/通知配置已在其他位置更新/);
  expect(host()).toHaveValue('draft.example.test');
  expect(saveButton()).toBeDisabled();
  fireEvent.click(screen.getByText('放弃草稿并加载最新配置'));
  await expectHost(newer.host);
  expect(screen.getByLabelText('SMTP 密码')).toHaveValue('');
  expect(save).not.toHaveBeenCalled();
}, 18000);

it('clears the editor and its draft immediately on session invalidation', async () => {
  mock();
  render(page());
  await setupDraft();
  act(() => resetResources());
  expect(screen.queryByLabelText('SMTP 密码')).toBeNull();
  expect(screen.queryByDisplayValue('draft.example.test')).toBeNull();
}, 18000);

it('keeps the next account intact when the old save completes late', async () => {
  const { load, save } = mock();
  const write = pending();
  save.mockReturnValueOnce(write.promise);
  const { rerender } = render(page());
  await expectHost();
  fireEvent.click(saveButton());
  await waitFor(() => expect(save).toHaveBeenCalledTimes(1), { timeout: 5000 });
  load.mockResolvedValue(result(newer));
  rerender(page({ ...admin, id: 'second' }));
  await act(async () => write.finish(result(source)));
  await expectHost(newer.host);
  expect(screen.queryByText('通知配置已保存')).toBeNull();
  expect(save).toHaveBeenCalledTimes(1);
}, 18000);

it.each([403, 410])('does not redisplay the previous settings after %i followed by a service outage', async status => {
  const { load, save } = mock();
  render(page());
  await setupDraft();
  load.mockResolvedValueOnce(result({ detail: '配置不可用' }, status))
    .mockResolvedValueOnce(result({ detail: '服务暂时中断' }, 503));
  reload();
  await screen.findByText('配置不可用', {}, { timeout: 5000 });
  expect(screen.queryByLabelText('SMTP 服务器')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: /重\s*试/ }));
  await screen.findByText('服务暂时中断', {}, { timeout: 5000 });
  expect(screen.queryByLabelText('SMTP 服务器')).toBeNull();
  expect(save).not.toHaveBeenCalled();
}, 20000);
