import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { SystemStatusPage } from './SystemStatusPage';

afterEach(() => vi.unstubAllGlobals());

it('distinguishes unavailable queue counts from an empty queue', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
    ok: true, json: async () => ({
      database_status: 'ok', database_engine: 'PostgreSQL', terminal: {}, security: {},
      diagnostic_scheduler: { status: 'running', counts_available: false,
        queued: null, running: null, retry_wait: null, active_slots: null },
      schedulers: { knowledge: { status: 'error', last_success_at: null } },
    }),
  }));
  render(<SystemStatusPage />);
  expect(await screen.findByText('队列统计不可用')).toBeVisible();
  expect(screen.getAllByText('— / —')).toHaveLength(2);
  expect(screen.getByText('同步异常')).toBeVisible();
});

it('shows the last checked platform status immediately on return and retains it on network failure', async () => {
  const request = vi.fn().mockResolvedValueOnce({
    ok: true, json: async () => ({
      database_status: 'ok', database_engine: 'PostgreSQL', checked_at: '2026-12-18T12:00:00Z',
      terminal: { max_connections: 3, idle_timeout_seconds: 60, max_duration_seconds: 300 },
      monitoring_interval_seconds: 300, knowledge_sync_interval_seconds: 3600,
      security: { scan_read_only_default: true, ai_direct_execution: false },
      diagnostic_scheduler: { status: 'running', queued: 1, running: 1, retry_wait: 0, active_slots: 1 },
    }),
  }).mockRejectedValueOnce(new Error('检查暂时失败'))
    .mockResolvedValueOnce({ ok: false, status: 403, json: async () => ({ detail: '已无权限' }) });
  vi.stubGlobal('fetch', request);
  const view = render(<SystemStatusPage />);
  await screen.findByText('PostgreSQL');
  view.unmount();
  render(<SystemStatusPage />);
  expect(screen.getByText('PostgreSQL')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: '刷新平台状态' }));
  expect(await screen.findByText('检查暂时失败')).toBeVisible();
  expect(screen.getByText('PostgreSQL')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: '刷新平台状态' }));
  expect(await screen.findByText('已无权限')).toBeVisible();
  expect(screen.queryByText('PostgreSQL')).toBeNull();
});
