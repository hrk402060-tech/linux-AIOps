import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { ConfigProvider } from 'antd';
import { afterEach, expect, it, vi } from 'vitest';
import { readResource } from '../hooks/resourceStore';
import { PatchesPage } from './PatchesPage';

const applied = {
  id: 'advice-2', asset_id: 'db-1', asset_name: '数据库', package_name: 'openssl', cve_id: 'CVE-test',
  current_version: '1.0-1', target_version: '1.0-2', verified_version: '1.0-2',
  status: 'pending_verification', execution_enabled: false, rollback_enabled: true,
  approval_phrase: 'APPROVE advice-2', rollback_id: 'a'.repeat(32), package_manager: 'apt', package_arch: 'amd64',
};
const response = (body: unknown) => ({ ok: true, json: async () => body });
afterEach(() => vi.unstubAllGlobals());

async function openRollback() {
  render(<ConfigProvider theme={{ token: { motion: false } }}><PatchesPage /></ConfigProvider>);
  fireEvent.click(await screen.findByRole('button', { name: '回退版本' }));
  const element = await screen.findByRole('dialog', { name: '回退软件包' });
  await waitFor(() => expect(element).toBeVisible());
  return within(element);
}

it('requires a separate confirmation, sends only a rollback receipt and reloads the result once', async () => {
  const restored = { ...applied, status: 'manual_confirmation', rollback_id: undefined, rollback_enabled: false,
    verified_version: applied.current_version };
  const request = vi.fn().mockResolvedValueOnce(response([applied])).mockResolvedValueOnce(response(restored))
    .mockResolvedValueOnce(response([restored]));
  vi.stubGlobal('fetch', request);
  const dialog = await openRollback();
  expect(JSON.stringify(readResource(['patches']))).not.toContain(applied.rollback_id);
  expect(dialog.getByText(/1\.0-2 → 1\.0-1/)).toBeVisible();
  expect(dialog.getByText(/APT · amd64/)).toBeVisible();
  const submit = dialog.getByRole('button', { name: '确认并回退' });
  fireEvent.change(dialog.getByLabelText('回退原因'), { target: { value: ' 业务异常 ' } });
  fireEvent.change(dialog.getByLabelText('确认文本'), { target: { value: '确认更新软件包' } });
  expect(submit).toBeDisabled();
  fireEvent.change(dialog.getByLabelText('确认文本'), { target: { value: '确认回退软件包' } });
  fireEvent.click(submit); fireEvent.click(submit);
  await waitFor(() => expect(screen.queryByRole('button', { name: '回退版本' })).toBeNull());
  expect(request).toHaveBeenCalledTimes(3);
  expect(request.mock.calls[1]).toEqual(['/api/v1/patches/advice-2/rollback', expect.objectContaining({
    method: 'POST',
    body: JSON.stringify({ reason: '业务异常', confirmation: '确认回退软件包', rollback_id: applied.rollback_id }),
  })]);
}, 15_000);

it('blocks an open confirmation when the latest rollback receipt changes', async () => {
  const request = vi.fn().mockResolvedValueOnce(response([applied]))
    .mockResolvedValueOnce(response([{ ...applied, rollback_id: 'b'.repeat(32) }]));
  vi.stubGlobal('fetch', request);
  const dialog = await openRollback();
  fireEvent.change(dialog.getByLabelText('回退原因'), { target: { value: '业务异常' } });
  fireEvent.change(dialog.getByLabelText('确认文本'), { target: { value: '确认回退软件包' } });
  const submit = dialog.getByRole('button', { name: '确认并回退' });
  expect(submit).toBeEnabled();
  fireEvent.click(screen.getByRole('button', { name: '刷新补丁建议' }));
  expect(await dialog.findByText(/确认信息无效/)).toBeVisible();
  expect(submit).toBeDisabled();
  expect(request).toHaveBeenCalledTimes(2);
}, 15_000);
