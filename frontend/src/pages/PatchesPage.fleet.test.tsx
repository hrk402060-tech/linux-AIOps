import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { ConfigProvider } from 'antd';
import { afterEach, expect, it, vi } from 'vitest';
import { PatchesPage } from './PatchesPage';

const advice = ['east', 'west'].map(id => ({
  id, asset_id: id, asset_name: id, package_name: 'libssl', current_version: '1', target_version: '2',
  severity: 'high', cve_id: 'CVE-test', status: 'pending_approval', batch_finding_ids: [id], history_count: 1,
}));
const id = '00000000-0000-4000-8000-000000000001';
const record = {
  id, state: 'ready', rollback: false, version: 4, size: 1, owner: 'admin', wave: [0], can_rollback: false,
  mine: true, total_hosts: 2, updated_at: new Date().toISOString(), expires_at: new Date(Date.now() + 300_000).toISOString(),
  hosts: advice.map(a => ({ asset_id: a.id, name: a.id, state: 'pending',
    packages: [{ name: a.package_name, before: '1', after: '2', arch: 'amd64', manager: 'apt' }] })),
};
const url = '/api/v1/patches/fleets';
afterEach(() => vi.unstubAllGlobals());

it('submits a wave only to the chosen online worker pool', async () => {
  const { dialog, writes } = await open('pending');
  fireEvent.click(dialog.getByRole('button', { name: '查看批次' }));
  fireEvent.click(await dialog.findByRole('switch', { name: '使用受信节点池' }));
  const preview = dialog.getByRole('button', { name: '预检本批' });
  expect(preview).toBeDisabled();
  fireEvent.mouseDown(await dialog.findByRole('combobox', { name: '受信节点池' }));
  fireEvent.click(await screen.findByText('east · 1 个进程', { selector: '.ant-select-item-option-content' }));
  fireEvent.click(preview);
  await waitFor(() => expect(writes[0].data).toEqual({ action: 'preview', version: 4, pool: 'east' }));
});

async function open(state = 'ready', rollback = false) {
  const writes: Array<{ path: string; data: unknown }> = [];
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit) => {
    if (path === '/api/v1/execution/control') return Response.json({ workers: [{ pool: 'east', name: 'one' }], jobs: [] });
    if (init.method === 'POST') {
      writes.push({ path, data: JSON.parse(String(init.body)) });
      state = 'running';
    }
    const row = { ...record, state, rollback };
    const body = path === '/api/v1/patches' ? advice : path.startsWith(url + '/') || init.method === 'POST'
      ? row : { items: [row], total: 1 };
    return { ok: true, json: async () => body };
  }));
  render(<ConfigProvider theme={{ token: { motion: false } }}><PatchesPage canFleet /></ConfigProvider>);
  await screen.findByText('east');
  fireEvent.click(await screen.findByRole('button', { name: '多机分批' }));
  const dialog = within(await screen.findByRole('dialog', { name: '多机分批补丁' }));
  await dialog.findByRole('button', { name: '查看批次' });
  return { dialog, writes };
}

it('creates a plan in first-selection order without sending package names or starting a transaction', async () => {
  const { dialog, writes } = await open();
  const create = dialog.getByRole('button', { name: '创建计划' });
  fireEvent.click(dialog.getByRole('checkbox', { name: '选择 west · libssl' }));
  expect(create).toBeDisabled();
  fireEvent.click(dialog.getByRole('checkbox', { name: '选择 east · libssl' }));
  fireEvent.click(create);
  await waitFor(() => expect(writes).toEqual([{ path: url, data: {
    id: expect.any(String), groups: [['west'], ['east']], size: 1,
  } }]));
});

it.each([false, true])('requires an exact current-wave acknowledgement: rollback=%s', async rollback => {
  const { dialog, writes } = await open('ready', rollback);
  fireEvent.click(dialog.getByRole('button', { name: '查看批次' }));
  const phrase = rollback ? '确认本批回退' : '确认本批更新';
  const apply = await dialog.findByRole('button', { name: phrase });
  expect(apply).toBeDisabled();
  fireEvent.change(dialog.getByLabelText('本批原因'), { target: { value: '维护窗口' } });
  fireEvent.change(dialog.getByLabelText('本批确认文本'), { target: { value: phrase } });
  await waitFor(() => expect(apply).toBeEnabled());
  fireEvent.click(apply);
  fireEvent.click(apply);
  await waitFor(() => expect(writes).toEqual([{ path: `${url}/${id}/commands`, data: {
    action: 'execute', version: 4, reason: '维护窗口', confirmation: phrase,
  } }]));
});

it('keeps an unverified fleet read-only after reopening', async () => {
  const { dialog } = await open('uncertain');
  fireEvent.click(dialog.getByRole('button', { name: '查看批次' }));
  await dialog.findByText(/禁止重试/);
  expect(dialog.queryByLabelText('本批确认文本')).toBeNull();
  expect(dialog.queryByRole('button', { name: '预检本批' })).toBeNull();
});
