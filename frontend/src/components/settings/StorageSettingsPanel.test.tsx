import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { ConfigProvider } from 'antd';
import { beforeEach, expect, it, vi } from 'vitest';
import { StorageSettingsPanel } from './StorageSettingsPanel';
import { createSettingsDataJob, getCleanupPreview, getSettingsDataJobs } from '../../api/settingsData';
vi.mock('../../api/settingsData', () => ({
  createSettingsDataJob: vi.fn(), getCleanupPreview: vi.fn(), getSettingsDataJobs: vi.fn(),
}));
const preview = () => ({
  retention_days: 30, cutoff_at: new Date(Date.now() - 30 * 86_400_000).toISOString(),
  expires_at: new Date(Date.now() + 300_000).toISOString(), confirmation_token: 'a'.repeat(64),
  counts: [{ resource: 'monitoring_snapshots', label: '服务器监控历史', count: 8 }], total: 8,
});
beforeEach(() => {
  vi.resetAllMocks(); vi.mocked(getSettingsDataJobs).mockResolvedValue({ items: [], total: 0 });
  vi.mocked(getCleanupPreview).mockResolvedValue(preview());
});
it('preserves the task and confirmation during a slow or failed refresh and retries only the read', async () => {
  const job = {
    id: 'task-1', kind: 'backup' as const, status: 'completed' as const, result: {},
    created_at: '2026-11-17T01:00:00Z', started_at: null, finished_at: null, error_code: null,
  };
  let fail!: (error: Error) => void;
  vi.mocked(getSettingsDataJobs).mockResolvedValueOnce({ items: [job], total: 1 })
    .mockImplementationOnce(() => new Promise((_, reject) => { fail = reject; }));
  const view = render(<StorageSettingsPanel tab="backup" />);
  const field = screen.getByLabelText('输入 yes 确认备份操作');
  fireEvent.change(field, { target: { value: 'ye' } });
  await screen.findByText('已完成');
  fireEvent.click(screen.getByLabelText('刷新数据任务'));
  expect(view.container.querySelector('.ant-spin-blur')).toBeNull();
  await act(async () => fail(new Error('任务读取超时')));
  expect(await screen.findByText(/保留上次数据/)).toBeVisible();
  expect(screen.getByText('已完成')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: /重\s*试/ }));
  await waitFor(() => expect(screen.queryByText('已完成')).not.toBeInTheDocument());
  expect(field).toHaveValue('ye');
  expect(createSettingsDataJob).not.toHaveBeenCalled();
});
it('previews only and enqueues cleanup only after explicit delete confirmation', async () => {
  render(<ConfigProvider theme={{ token: { motion: false } }}><StorageSettingsPanel tab="cleanup" /></ConfigProvider>);
  await waitFor(() => expect(getSettingsDataJobs).toHaveBeenCalledOnce());
  expect(screen.getByRole('button', { name: '执行清理' })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: '统计清理范围' }));
  await screen.findByText('服务器监控历史');
  expect(createSettingsDataJob).not.toHaveBeenCalled();
  fireEvent.change(screen.getByRole('textbox', { name: '输入 delete 确认清理' }), { target: { value: 'yes' } });
  expect(screen.getByRole('button', { name: '执行清理' })).toBeDisabled();
  fireEvent.change(screen.getByRole('textbox', { name: '输入 delete 确认清理' }), { target: { value: 'delete' } });
  vi.mocked(createSettingsDataJob).mockResolvedValue({
    id: 'cleanup-1', kind: 'cleanup', status: 'queued', result: {},
    created_at: '2026-11-17T01:00:00Z', started_at: null, finished_at: null, error_code: null,
  });
  fireEvent.click(screen.getByRole('button', { name: '执行清理' }));
  await waitFor(() => expect(createSettingsDataJob).toHaveBeenCalledWith({
    kind: 'cleanup', confirmation: 'delete', preview: expect.objectContaining({ total: 8, confirmation_token: 'a'.repeat(64) }),
  }));
  expect(await screen.findByText('历史清理已提交后台执行')).toBeInTheDocument();
});
it('does not claim native-engine production recovery from SQLite validation', async () => {
  render(<StorageSettingsPanel tab="backup" />);
  expect(screen.getByText(/此处验证加密备份能否恢复到隔离 SQLite。PostgreSQL 原生归档需另做恢复演练。/)).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '创建备份' })).toBeDisabled();
});
it('ignores a stale cleanup preview after switching to the backup tab', async () => {
  let resolvePreview: ((value: Awaited<ReturnType<typeof getCleanupPreview>>) => void) | undefined;
  vi.mocked(getCleanupPreview).mockImplementationOnce(() => new Promise((resolve) => { resolvePreview = resolve; }));
  const view = render(<StorageSettingsPanel tab="cleanup" />);
  fireEvent.click(screen.getByRole('button', { name: '统计清理范围' }));
  view.rerender(<StorageSettingsPanel tab="backup" />);
  await act(async () => resolvePreview?.({
    ...preview(),
    counts: [{ resource: 'monitoring_snapshots', label: '旧预览范围', count: 8 }], total: 8,
  }));
  expect(screen.queryByText('旧预览范围')).not.toBeInTheDocument();
  view.rerender(<StorageSettingsPanel tab="cleanup" />);
  expect(screen.getByRole('button', { name: '执行清理' })).toBeDisabled();
});
