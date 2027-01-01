import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { ConfigProvider } from 'antd';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { denyResource, invalidateResources, readResource, resetResources } from '../../hooks/resourceStore';
import { ResourceVisibility } from '../../hooks/useResource';
import { NativeRecovery } from './NativeRecovery';

const url = '/api/v1/platform-maintenance/recovery';
const backup = { id: '1'.repeat(32), created_at: '2027-01-01T01:00:00Z', tables: 84, rows: 132 };
const state = { revision: '2'.repeat(32), phase: 'ready', candidate: null, previous: null, points: [backup], requested: null };
const button = (name: string) => screen.getByRole('button', { name });
const json = (data: unknown = state, status = 200) => new Response(JSON.stringify(data), { status });
let current: Record<string, unknown>;
let submit: () => Promise<Response>;
let read: () => Promise<Response>;
const writes: Record<string, unknown>[] = [];
const fetcher = vi.fn(async (endpoint: string, init: RequestInit) => {
  expect(endpoint).toBe(url);
  expect(init.cache).toBe('no-store');
  if (init.method !== 'POST') return read();
  writes.push(JSON.parse(String(init.body)));
  return submit();
});
beforeEach(() => {
  writes.length = 0;
  current = { ...state };
  fetcher.mockClear();
  read = async () => json(current);
  submit = async () => {
    const { action, target } = writes[0];
    current = { ...current, revision: '3'.repeat(32), requested: { action, target } };
    return json(current, 202);
  };
  vi.stubGlobal('fetch', fetcher);
});
afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); });
const view = (visible = true) => <ConfigProvider theme={{ token: { motion: false } }}>
  <ResourceVisibility.Provider value={visible}><NativeRecovery /></ResourceVisibility.Provider>
</ConfigProvider>;
async function open(name = '准备恢复') {
  fireEvent.click(await screen.findByRole('button', { name }));
  return within(await screen.findByRole('dialog'));
}
const recheck = () => act(async () => invalidateResources(['platform-maintenance']));

it.each([
  ['申请原生备份', 'backup', null, 'ready'],
  ['准备恢复', 'restore', backup.id, 'ready'],
  ['申请切换', 'switch', 'a'.repeat(32), 'prepared'],
  ['申请回切', 'revert', 'b'.repeat(32), 'switched'],
] as const)('%s 绑定版本和完整手输目标，受理后等待运维，不重复提交', async (name, action, target, phase) => {
  current = { ...state, phase, candidate: action === 'switch' ? target : null, previous: action === 'revert' ? target : null };
  render(view());
  const modal = await open(name);
  const send = modal.getByRole('button', { name: '提交申请' });
  const field = modal.getByRole('textbox');
  expect(send).toBeDisabled();
  const confirmation = target ?? 'backup';
  fireEvent.change(field, { target: { value: confirmation.slice(0, -1) } });
  expect(send).toBeDisabled();
  fireEvent.change(field, { target: { value: confirmation } });
  fireEvent.click(send);
  fireEvent.click(send);
  await screen.findByText(/待运维执行/);
  expect(writes).toEqual([{ action, target, confirmation, revision: state.revision }]);
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(screen.queryAllByRole('button', { name }).every(item => item.hasAttribute('disabled'))).toBe(true);
});

it('慢请求未返回前不显示空状态或可用操作，已确认的空清单才允许备份', async () => {
  let finish!: (value: Response) => void;
  read = () => new Promise(resolve => { finish = resolve; });
  render(view());
  expect(screen.queryByText('暂无原生恢复点')).toBeNull();
  expect(screen.queryByRole('button', { name: '申请原生备份' })).toBeNull();
  await act(async () => finish(json({ ...state, points: [] })));
  expect(await screen.findByText('暂无原生恢复点')).toBeVisible();
  expect(button('申请原生备份')).toBeEnabled();
});

it('刷新版本更改，已输入确认立即失效', async () => {
  render(view());
  const dialog = await open();
  fireEvent.change(dialog.getByRole('textbox'), { target: { value: backup.id } });
  current = { ...state, revision: 'a'.repeat(32) };
  await recheck();
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  expect((await open()).getByRole('textbox')).toHaveValue('');
  expect(writes).toEqual([]);
});

it('短暂错误保留列表并禁用操作；读取重试不重放写入', async () => {
  render(view());
  await open();
  read = async () => json({}, 503);
  await recheck();
  await screen.findByText(/保留上次数据/);
  expect(screen.getByText(backup.id)).toBeVisible();
  expect(button('准备恢复')).toBeDisabled();
  expect(screen.queryByRole('dialog')).toBeNull();
  read = async () => json();
  fireEvent.click(button('刷新原生恢复点'));
  await waitFor(() => expect(button('准备恢复')).toBeEnabled());
  expect(writes).toEqual([]);
});

it.each([403, 404])('权限或配置丢失 %i 时不留恢复点及弹窗', async status => {
  render(view());
  const dialog = await open();
  fireEvent.change(dialog.getByRole('textbox'), { target: { value: backup.id } });
  read = async () => json({}, status);
  await recheck();
  await waitFor(() => expect(screen.queryByText(backup.id)).toBeNull());
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(readResource(['platform-maintenance', 'recovery'])).toBeUndefined();
  if (status === 404) expect(screen.queryByText('PostgreSQL 原生恢复')).toBeNull();
});

it('提交结果不明时仅重查，不重放，也不显示执行成功', async () => {
  render(view());
  const modal = await open();
  submit = () => Promise.reject(new TypeError('timeout'));
  fireEvent.change(modal.getByRole('textbox'), { target: { value: backup.id } });
  fireEvent.click(modal.getByRole('button', { name: '提交申请' }));
  await screen.findByText(/提交结果未确认/);
  await recheck();
  expect(writes).toHaveLength(1);
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(screen.queryByText(/待运维执行/)).toBeNull();
});

it('前一会话的迟到写入响应不能向新会话确认成功', async () => {
  let finish!: (value: Response) => void;
  submit = () => new Promise(resolve => { finish = resolve; });
  const ui = render(view());
  const modal = await open();
  fireEvent.change(modal.getByRole('textbox'), { target: { value: backup.id } });
  fireEvent.click(modal.getByRole('button', { name: '提交申请' }));
  act(() => resetResources());
  ui.unmount();
  current = { ...state, points: [] };
  render(view());
  await screen.findByText('暂无原生恢复点');
  await act(async () => finish(json({ ...state, requested: { action: 'restore', target: backup.id } }, 202)));
  expect(screen.queryByText(/待运维执行/)).toBeNull();
  expect(screen.queryByText(backup.id)).toBeNull();
});

it('隐藏时清空输入，重新可见后重新查询；撤权释放缓存', async () => {
  const ui = render(view());
  await open();
  ui.rerender(view(false));
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(screen.queryByText(backup.id)).toBeNull();
  current = { ...state, points: [] };
  ui.rerender(view());
  await screen.findByText('暂无原生恢复点');
  act(() => denyResource('platform-maintenance', Object.assign(new Error('回收'), { status: 403 })));
  expect(screen.queryByText('暂无原生恢复点')).toBeNull();
});

it.each(['detached', 'failed'])('异常状态 %s 不派发操作', async phase => {
  current = { ...state, phase };
  render(view());
  await screen.findByText(backup.id);
  expect(screen.queryAllByRole('button', { name: /申请|准备恢复/ }).every(el => el.hasAttribute('disabled'))).toBe(true);
});

it('运维撤销同一版本的待办后解除锁定，仍须重新输入目标', async () => {
  submit = async () => {
    current = { ...current, requested: { action: 'restore', target: backup.id } };
    return json(current, 202);
  };
  render(view());
  const modal = await open();
  fireEvent.change(modal.getByRole('textbox'), { target: { value: backup.id } });
  fireEvent.click(modal.getByRole('button', { name: '提交申请' }));
  await screen.findByText(/待运维执行/);
  current = { ...state };
  await recheck();
  await waitFor(() => expect(button('准备恢复')).toBeEnabled());
  expect((await open()).getByRole('textbox')).toHaveValue('');
  expect(writes).toHaveLength(1);
});

it('已失效申请不显示为待执行，原生恢复点仍需重新核对', async () => {
  current = { ...state, requested: { action: 'restore', target: backup.id } };
  render(view());
  await screen.findByText(/待运维执行/);
  read = async () => json({}, 409);
  await recheck();
  expect(await screen.findByText(/状态冲突/)).toBeVisible();
  expect(screen.queryByText(/待运维执行/)).toBeNull();
  expect(button('准备恢复')).toBeDisabled();
});

it('异常候选库信息不能当作正常恢复点处理', async () => {
  current = { ...state, candidate: 'a'.repeat(32) };
  render(view());
  expect(await screen.findByText(/状态不完整/)).toBeVisible();
  expect(screen.queryByRole('button', { name: '准备恢复' })).toBeNull();
});
