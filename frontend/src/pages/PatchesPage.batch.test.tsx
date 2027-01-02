import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { ConfigProvider } from 'antd';
import { afterEach, expect, it, vi } from 'vitest';
import { readResource } from '../hooks/resourceStore';
import { PatchesPage } from './PatchesPage';

const ids = ['one', 'two'];
const receipt = 'b'.repeat(32);
const plan = {
  plan_id: 'e'.repeat(32), expires_at: new Date(Date.now() + 300_000).toISOString(),
  packages: ids.map(name => ({ name, manager: 'apt', arch: 'amd64', before: '1.0', after: '2.0' })),
};
const ready = ids.map(id => ({
  id, asset_id: 'asset', asset_name: '数据库', cve_id: `CVE-${id}`, package_name: id,
  current_version: '1.0', target_version: '2.0', execution_enabled: true, status: 'pending_approval',
  batch_finding_ids: [id], approval_phrase: `APPROVE ${id}`,
}));
const applied = ready.map(row => ({
  ...row, execution_enabled: false, batch_finding_ids: undefined, batch_rollback_id: receipt,
  batch_rollback_ids: ids, status: 'pending_verification', verified_version: '2.0',
}));
const response = (body: unknown) => ({ ok: true, json: async () => body });
afterEach(() => vi.unstubAllGlobals());

function openList(rows: unknown[]) {
  const request = vi.fn().mockResolvedValueOnce(response(rows)).mockResolvedValueOnce(response(plan))
    .mockResolvedValueOnce(response(rows));
  vi.stubGlobal('fetch', request);
  render(<ConfigProvider theme={{ token: { motion: false } }}><PatchesPage /></ConfigProvider>);
  return request;
}

it('limits selection to one asset and needs explicit confirmation after a joint preflight', async () => {
  const request = openList([...ready, { ...ready[0], id: 'three', package_name: 'three', asset_id: 'other',
    batch_finding_ids: ['three'] }]);
  fireEvent.click(await screen.findByRole('checkbox', { name: '选择 one' }));
  expect(screen.getByRole('checkbox', { name: '选择 three' })).toBeDisabled();
  const preview = screen.getByRole('button', { name: '联合预检' });
  expect(preview).toBeDisabled();
  fireEvent.click(screen.getByRole('checkbox', { name: '选择 two' }));
  fireEvent.click(preview);
  const dialog = within(await screen.findByRole('dialog', { name: '联合更新软件包' }));
  const submit = await dialog.findByRole('button', { name: '确认联合更新' });
  await waitFor(() => expect(request).toHaveBeenCalledTimes(3));
  expect(request.mock.calls[1][0]).toBe('/api/v1/patches/batches/preflight');
  expect(JSON.parse(request.mock.calls[1][1].body)).toEqual({ finding_ids: ids });
  expect(JSON.stringify(readResource(['patches']))).not.toContain(plan.plan_id);
  expect(submit).toBeDisabled();
  fireEvent.change(dialog.getByLabelText('变更原因'), { target: { value: '业务维护' } });
  fireEvent.change(dialog.getByLabelText('确认文本'), { target: { value: '确认联合更新' } });
  await waitFor(() => expect(submit).toBeEnabled());
  request.mockResolvedValueOnce(response({ status: 'pending_verification' })).mockResolvedValueOnce(response(applied));
  fireEvent.click(submit); fireEvent.click(submit);
  await screen.findAllByRole('button', { name: '整批回退' });
  expect(request).toHaveBeenCalledTimes(5);
  expect(request.mock.calls[3][0]).toBe('/api/v1/patches/batches/execute');
  expect(JSON.parse(request.mock.calls[3][1].body)).toEqual({
    finding_ids: ids, plan_id: plan.plan_id, reason: '业务维护', confirmation: '确认联合更新',
  });
}, 20_000);

it('checks the entire receipt again and invalidates a changed rollback plan', async () => {
  const request = openList(applied);
  fireEvent.click((await screen.findAllByRole('button', { name: '整批回退' }))[0]);
  const dialog = within(await screen.findByRole('dialog', { name: '整批回退软件包' }));
  const submit = await dialog.findByRole('button', { name: '确认整批回退' });
  expect(JSON.parse(request.mock.calls[1][1].body)).toEqual({ finding_ids: ids, rollback_id: receipt });
  expect(JSON.stringify(readResource(['patches']))).not.toContain(receipt);
  fireEvent.change(dialog.getByLabelText('变更原因'), { target: { value: '业务异常' } });
  fireEvent.change(dialog.getByLabelText('确认文本'), { target: { value: '确认整批回退' } });
  await waitFor(() => expect(submit).toBeEnabled());
  request.mockResolvedValueOnce(response(applied.map(row => ({ ...row, batch_rollback_id: 'c'.repeat(32) }))));
  fireEvent.click(screen.getByRole('button', { name: '刷新补丁建议' }));
  await dialog.findByText(/请重新预检/);
  expect(submit).toBeDisabled();
  expect(request).toHaveBeenCalledTimes(4);
}, 20_000);
