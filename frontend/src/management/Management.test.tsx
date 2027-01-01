import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { Management } from './Management';

const admin = { id: 'user', username: 'owner', role: 'admin', must_change_password: false, enabled: true };
const healthy = { status: 'healthy', database: 'ok', schema_revision: 'schema-test', checked_at: '2026-01-01T00:00:00Z' };
const relocation = {
  backed_up_at: '2025-12-31T19:00:00Z', restored_at: '2025-12-31T22:14:05.123456+00:00',
  source_suffix: '0a10bcde', tables: 84, rows: 1250, artifacts: 0,
};
const reply = (body: unknown, status = 200) => new Response(status === 204 ? null : JSON.stringify(body), { status });
function mount(routes: Record<string, (request: RequestInit) => Response | Promise<Response>> = {}) {
  const handlers = {
    'GET auth/me': () => reply(admin), 'GET system/status': () => reply(healthy), ...routes,
  } as typeof routes;
  const calls: string[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
    const key = `${init.method ?? 'GET'} ${url.replace('/api/v1/', '')}`;
    calls.push(key);
    return handlers[key]?.(init) ?? reply({}, 404);
  }));
  render(<Management />);
  return calls;
}
const input = (name: string, value: string) => fireEvent.change(screen.getByLabelText(name), { target: { value } });
const click = async (name: string) => fireEvent.click(await screen.findByRole('button', { name }));
afterEach(() => vi.unstubAllGlobals());

it('requires a password change before loading resources and clears data on logout', async () => {
  const calls = mount({
    'GET auth/me': () => reply({}, 401),
    'POST auth/login': () => reply({ ...admin, must_change_password: true }),
    'POST auth/change-password': () => reply(admin), 'POST auth/logout': () => reply(null, 204),
  });
  await screen.findByLabelText('用户名');
  const temporary = `Temp!${Date.now()}`;
  input('用户名', 'owner'); input('密码', temporary);
  await click('登录');
  await screen.findByText('首次登录修改密码');
  expect(calls).toEqual(['GET auth/me', 'POST auth/login']);
  input('当前密码', temporary); input('新密码', `${temporary}a`); input('确认新密码', `${temporary}a`);
  await click('修改密码并进入');
  await screen.findByText('schema-test');
  expect(screen.queryByText(/迁入记录/)).toBeNull();
  await click('退出登录');
  expect(await screen.findByLabelText('用户名')).toHaveValue('');
  expect(screen.queryByText('schema-test')).toBeNull();
  expect(calls.at(-1)).toBe('POST auth/logout');
});

it('never reads admin data for accounts with no grants', async () => {
  const calls = mount({ 'GET auth/me': () => reply({ ...admin, role: 'operator', permissions: [] }) });
  await screen.findByText('暂无管理权限');
  expect(screen.queryByText('用户管理')).toBeNull();
  expect(calls).toEqual(['GET auth/me', 'GET system/preferences']);
});

it('loses access immediately after a permission change', async () => {
  let permissions = ['system:read'];
  mount({ 'GET auth/me': () => reply({ ...admin, role: 'auditor', permissions }),
    'GET system/status': () => reply({ ...healthy, relocation }) });
  await screen.findByText(relocation.source_suffix);
  permissions = [];
  act(() => window.dispatchEvent(new Event('focus')));
  await screen.findByText('暂无管理权限');
  expect(screen.queryByText('schema-test')).toBeNull();
  expect(screen.queryByText(relocation.source_suffix)).toBeNull();
});

it('shows the verified relocation fields in platform time and removes them on a fresh ordinary status', async () => {
  let restored = true;
  const calls = mount({
    'GET system/status': () => reply({ ...healthy, relocation: restored ? relocation : null }),
    'GET system/settings': () => reply({ basic: { platform_name: '管理中心', timezone: 'Asia/Shanghai',
      display_density: 'comfortable' }, revisions: { basic: 'r1' } }),
  });
  await screen.findByText('schema-test');
  expect(screen.getByText('迁入记录')).toBeInTheDocument();
  expect(screen.getByText('来源安装号后 8 位')).toBeInTheDocument();
  expect(screen.getByText(relocation.source_suffix)).toBeInTheDocument();
  expect(screen.getByText('2026/1/1 03:00:00')).toBeInTheDocument();
  expect(screen.getByText('2026/1/1 06:14:05')).toBeInTheDocument();
  expect(screen.getByText('84 张表，1,250 行数据，0 个可复验备份文件')).toBeInTheDocument();
  expect(calls.filter(key => key === 'GET system/status')).toHaveLength(1);
  restored = false;
  await click('刷新平台状态');
  await waitFor(() => expect(screen.queryByText('迁入记录')).toBeNull());
  expect(screen.queryByText(relocation.source_suffix)).toBeNull();
  expect(screen.queryByText(/无法核实/)).toBeNull();
  expect(screen.getAllByRole('row')).toHaveLength(4);
});

it.each([
  { source_suffix: '0123456789abcdef' }, { source_suffix: '0A10BCDE' }, { artifacts: undefined },
  { rows: -1 }, { tables: 0 }, { artifacts: 0.1 }, { rows: '123' },
  { backed_up_at: '2025-02-30T20:00:00Z' }, { restored_at: '2025-12-31T15:00:00Z' },
  { restored_at: 'invalid' }, { status: 'invalid' },
])('rejects an inconsistent relocation record without showing any of its fields: %j', async patch => {
  mount({ 'GET system/status': () => reply({ ...healthy, relocation: { ...relocation, ...patch } }) });
  await screen.findByText('schema-test');
  expect(screen.getByText(/无法核实迁入记录/)).toBeInTheDocument();
  expect(screen.queryByText('迁入记录')).toBeNull();
  expect(screen.queryByText(/0a10bcde|0123456789abcdef|0A10BCDE|Invalid Date|84 张表/)).toBeNull();
});

it('keeps a draft and sends the actual version only once after a settings conflict', async () => {
  const saved: RequestInit[] = [];
  const calls = mount({
    'GET system/settings': () => reply({ basic: { platform_name: '管理平台', timezone: 'Asia/Shanghai',
      display_density: 'comfortable' }, revisions: { basic: saved.length ? 'r2' : 'r1' } }),
    'PUT system/settings/basic': init => { saved.push(init); return reply({}, 409); },
  });
  await click('平台设置');
  await screen.findByDisplayValue('管理平台');
  input('平台名称', '新平台');
  await click('保存设置');
  await waitFor(() => expect(calls.filter(call => call === 'GET system/settings')).toHaveLength(2));
  expect(saved).toHaveLength(1);
  expect(new Headers(saved[0].headers).get('if-match')).toBe('r1');
  expect(screen.getByLabelText('平台名称')).toHaveValue('新平台');
  expect(screen.getByRole('button', { name: '保存设置' })).toBeDisabled();
});

it('requires explicit confirmation and refreshes backup jobs on creation', async () => {
  const payloads: unknown[] = [];
  const calls = mount({
    'GET system/data-jobs?category=backup&offset=0&limit=20': () => reply({ items: [], total: 0 }),
    'POST system/data-jobs': init => { payloads.push(JSON.parse(String(init.body))); return reply({}, 202); },
  });
  await click('数据备份');
  await screen.findByText('暂无备份记录');
  await click('创建备份');
  expect(screen.getByRole('button', { name: '确认提交' })).toBeDisabled();
  input('确认内容', 'yes');
  await click('确认提交');
  await waitFor(() => expect(calls.filter(call => call.startsWith('GET system/data-jobs'))).toHaveLength(2));
  expect(payloads).toEqual([{ kind: 'backup', confirmation: 'yes' }]);
});

const catalog = { businesses: [{ id: 'b1', name: '订单平台', code: 'ORDER', lifecycle_status: 'active', applications: [] }] };
it('only offers viewing to a business reader', async () => {
  const calls = mount({
    'GET auth/me': () => reply({ ...admin, role: 'operator', permissions: ['cmdb:read'] }),
    'GET cmdb/tree?lifecycle=all': () => reply(catalog),
  });
  await screen.findByText('订单平台');
  for (const name of ['新建', '编辑', '变更状态', '功能授权']) {
    expect(screen.queryByRole('button', { name })).toBeNull();
  }
  expect(calls).not.toContain('GET system/status');
});

it('sends an edited business without unrelated fields and reports a conflict inside the modal', async () => {
  const payloads: unknown[] = [];
  mount({
    'GET cmdb/tree?lifecycle=all': () => reply(catalog),
    'PATCH cmdb/businesses/b1': init => {
      payloads.push(JSON.parse(String(init.body)));
      return reply({ detail: '编码已存在' }, 409);
    },
  });
  await click('业务目录');
  await click('编辑');
  await screen.findByDisplayValue('订单平台');
  input('名称', '订单中心');
  const dialog = within(screen.getByRole('dialog'));
  fireEvent.click(dialog.getByRole('button', { name: /保\s*存/ }));
  await dialog.findByText('编码已存在');
  expect(dialog.getByLabelText('名称')).toHaveValue('订单中心');
  expect(payloads).toEqual([{ name: '订单中心', code: 'ORDER' }]);
});

it('does not restore prior data after receiving an expired session event', async () => {
  let resolve!: (response: Response) => void;
  const status = new Promise<Response>(complete => { resolve = complete; });
  const calls = mount({ 'GET system/status': () => status });
  await waitFor(() => expect(calls).toContain('GET system/status'));
  act(() => window.dispatchEvent(new Event('sentinel:session-expired')));
  await screen.findByLabelText('用户名');
  await act(async () => { resolve(reply(healthy)); await status; });
  expect(screen.queryByText('schema-test')).toBeNull();
  expect(screen.getByLabelText('用户名')).toBeInTheDocument();
});

it('applies saved administrator preferences on entry and clears them at logout', async () => {
  mount({
    'GET system/settings': () => reply({ basic: { platform_name: '生产管理中心', timezone: 'UTC', display_density: 'compact' },
      revisions: { basic: 'r1' } }),
    'POST auth/logout': () => reply(null, 204),
  });
  await screen.findByText('生产管理中心');
  expect(document.documentElement.dataset.timezone).toBe('UTC');
  expect(document.documentElement.dataset.density).toBe('compact');
  await click('退出登录');
  await screen.findByLabelText('用户名');
  expect(document.documentElement.dataset.timezone).toBe('Asia/Shanghai');
  expect(document.title).not.toContain('生产管理中心');
});

it('loads display preferences without requesting the administrative settings as an operator', async () => {
  const calls = mount({
    'GET auth/me': () => reply({ ...admin, role: 'operator', permissions: ['system:read'] }),
    'GET system/preferences': () => reply({ platform_name: '值班中心', timezone: 'UTC', display_density: 'compact' }),
  });
  await screen.findByText('值班中心');
  expect(document.documentElement.dataset.timezone).toBe('UTC');
  expect(document.documentElement.dataset.density).toBe('compact');
  expect(calls).not.toContain('GET system/settings');
  expect(screen.queryByText('平台设置')).toBeNull();
});
