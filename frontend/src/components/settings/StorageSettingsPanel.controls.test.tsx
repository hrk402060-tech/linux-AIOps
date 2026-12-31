import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import { invalidateResources } from '../../hooks/resourceStore';
import { createSettingsDataJob, getCleanupPreview, getSettingsDataJobs, type SettingsDataJob } from '../../api/settingsData';
import { StorageSettingsPanel } from './StorageSettingsPanel';

vi.mock('../../api/settingsData', () => ({
  createSettingsDataJob: vi.fn(), getCleanupPreview: vi.fn(), getSettingsDataJobs: vi.fn(),
}));
const fixture = (): SettingsDataJob => ({
  id: 'only-backup', kind: 'backup', status: 'completed', result: {},
  created_at: '2026-11-17T01:00:00Z', started_at: null, finished_at: null, error_code: null,
});
const preview = () => ({
  retention_days: 30, cutoff_at: new Date(Date.now() - 30 * 86_400_000).toISOString(),
  expires_at: new Date(Date.now() + 300_000).toISOString(), confirmation_token: 'a'.repeat(64),
  counts: [{ resource: 'monitoring_snapshots', label: '可清理的监控历史', count: 8 }], total: 8,
});
const button = (name: string) => screen.getByRole('button', { name });
const input = () => screen.getByLabelText('输入 delete 确认清理');
async function confirmPreview() {
  render(<StorageSettingsPanel tab="cleanup" />);
  await screen.findByText('暂无数据任务');
  fireEvent.click(button('统计清理范围'));
  await screen.findByText('可清理的监控历史');
  fireEvent.change(input(), { target: { value: 'delete' } });
  expect(button('执行清理')).toBeEnabled();
}
beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(getSettingsDataJobs).mockResolvedValue({ items: [], total: 0 });
  vi.mocked(getCleanupPreview).mockResolvedValue(preview());
});

it('再次统计失败时不能继续使用上次预览和确认', async () => {
  await confirmPreview();
  vi.mocked(getCleanupPreview).mockRejectedValueOnce(new Error('统计失败'));
  fireEvent.click(button('统计清理范围'));
  await screen.findByText('统计失败');
  expect(button('执行清理')).toBeDisabled();
  expect(input()).toHaveValue('');
  expect(screen.queryByText('可清理的监控历史')).toBeNull();
  expect(createSettingsDataJob).not.toHaveBeenCalled();
});

it('列表失去权限时清除统计内容和确认，重试成功后不重放操作', async () => {
  await confirmPreview();
  vi.mocked(getSettingsDataJobs).mockRejectedValueOnce(Object.assign(new Error('权限已收回'), { status: 403 }));
  await act(async () => invalidateResources(['system']));
  expect(screen.queryByText('可清理的监控历史')).toBeNull();
  expect(screen.queryByDisplayValue('delete')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: /重\s*试/ }));
  await screen.findByText('暂无数据任务');
  expect(button('执行清理')).toBeDisabled();
  expect(createSettingsDataJob).not.toHaveBeenCalled();
});

it('任务按类型从服务端分页，翻页不沿用已确认输入', async () => {
  const first = Array.from({ length: 8 }, (_, i) => ({ ...fixture(), id: `row-${i}` }));
  vi.mocked(getSettingsDataJobs).mockResolvedValueOnce({ items: first, total: 9 })
    .mockResolvedValueOnce({ items: [{ ...fixture(), error_code: '第九条' }], total: 9 });
  render(<StorageSettingsPanel tab="backup" />);
  await screen.findAllByText('已完成');
  expect(getSettingsDataJobs).toHaveBeenCalledWith(expect.any(AbortSignal), 'backup', 0, 8);
  fireEvent.change(screen.getByLabelText('输入 yes 确认备份操作'), { target: { value: 'yes' } });
  fireEvent.click(screen.getByText('2'));
  await screen.findByText('第九条');
  expect(getSettingsDataJobs).toHaveBeenLastCalledWith(expect.any(AbortSignal), 'backup', 8, 8);
  expect(screen.getByLabelText('输入 yes 确认备份操作')).toHaveValue('');
});

it('重新验证须独立确认指定备份，不能沿用创建备份的 yes', async () => {
  vi.mocked(getSettingsDataJobs).mockResolvedValueOnce({ items: [fixture()], total: 1 });
  render(<StorageSettingsPanel tab="backup" />);
  await screen.findByText('已完成');
  fireEvent.change(screen.getByLabelText('输入 yes 确认备份操作'), { target: { value: 'yes' } });
  fireEvent.click(button('重新验证'));
  expect(createSettingsDataJob).not.toHaveBeenCalled();
  const confirmation = within(await screen.findByRole('dialog'));
  await waitFor(() => expect(confirmation.getByText('only-backup')).toBeVisible(), { timeout: 5000 });
  expect(confirmation.getByRole('button', { name: '确认重新验证' })).toBeDisabled();
  fireEvent.change(confirmation.getByRole('textbox'), { target: { value: 'yes' } });
  vi.mocked(createSettingsDataJob).mockResolvedValueOnce({ ...fixture(), id: 'verified', kind: 'verify_backup', status: 'queued' });
  fireEvent.click(confirmation.getByRole('button', { name: '确认重新验证' }));
  expect(createSettingsDataJob).toHaveBeenCalledWith({ kind: 'verify_backup', confirmation: 'yes', backup_job_id: 'only-backup' });
});
