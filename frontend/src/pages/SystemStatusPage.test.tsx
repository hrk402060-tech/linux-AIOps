import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import type { KnowledgeRoundStatus, KnowledgeSchedulerStatus, KnowledgeSyncRound, SystemStatus } from '../api/system';
import { formatPlatformDateTime } from '../utils/platformPreferences';
import { PlatformStatus } from './PlatformStatus';
import { SystemStatusPage } from './SystemStatusPage';

afterEach(() => vi.unstubAllGlobals());

function platformStatus(knowledge?: KnowledgeSchedulerStatus): SystemStatus {
  return {
    database_status: 'ok', database_engine: 'PostgreSQL', schema_revision: '20261218',
    monitoring_interval_seconds: 300, knowledge_sync_interval_seconds: 3600,
    terminal: { max_connections: 3, idle_timeout_seconds: 60, max_duration_seconds: 300, host_key_verification: true },
    security: { scan_read_only_default: true, ai_direct_execution: false, credential_encryption: 'AES-256-GCM', authentication: 'password_session' },
    diagnostic_scheduler: {
      enabled: true, started_at: null, last_loop_at: '2026-12-18T01:00:00Z', last_claim_at: null,
      status: 'running', stale_after_seconds: 60, recovered_jobs: 0, last_error: null, last_error_at: null,
      counts_available: true, queued: 0, running: 0, retry_wait: 0, active_slots: 0,
    },
    schedulers: { knowledge },
    checked_at: '2026-12-18T01:00:00Z',
  };
}

function runtimeRound(status: KnowledgeRoundStatus, overrides: Partial<KnowledgeSyncRound> = {}): KnowledgeSyncRound {
  return {
    status, success_count: 2, failed_count: 0, unfinished_count: 0,
    started_at: '2026-12-18T01:00:00Z', finished_at: '2026-12-18T01:05:00Z', basis: 'runtime',
    ...overrides,
  };
}

const roundStates: Array<[KnowledgeRoundStatus, string]> = [
  ['running', '同步中'], ['succeeded', '成功'], ['partial', '部分成功'],
  ['failed', '失败'], ['no_records', '无记录'], ['unknown', '未知'],
];

it.each(roundStates)('shows the knowledge round state %s as %s', (status, label) => {
  render(<PlatformStatus status={platformStatus({
    status: status === 'failed' ? 'error' : 'running', loop_status: 'running',
    last_success_at: null, last_error_at: null, last_source_success_at: null,
    round: runtimeRound(status, { failed_count: status === 'failed' ? 1 : 0 }),
  })} />);
  expect(screen.getByText(label)).toBeVisible();
  expect(screen.getByText(/^本轮：成功 2 \/ 失败 /)).toBeVisible();
});

it('shows unknown round counts as dashes instead of zero', () => {
  render(<PlatformStatus status={platformStatus({
    status: 'waiting', loop_status: 'running', last_success_at: null, last_error_at: null, last_source_success_at: null,
    round: runtimeRound('unknown', {
      success_count: null, failed_count: null, unfinished_count: null, started_at: null, finished_at: null,
    }),
  })} />);
  expect(screen.getByText('本轮：成功 — / 失败 — / 未完成 —')).toBeVisible();
  expect(screen.queryByText(/成功 0/)).toBeNull();
});

it('does not hide a stopped or degraded knowledge scheduler behind a successful round', () => {
  render(<PlatformStatus status={platformStatus({
    status: 'error', loop_status: 'stopped', last_success_at: '2026-12-18T00:30:00Z',
    last_error_at: '2026-12-18T00:40:00Z', last_source_success_at: '2026-12-18T00:35:00Z',
    round: runtimeRound('succeeded'),
  })} />);
  expect(screen.getByText('已停止')).toBeVisible();
  expect(screen.getByText('同步异常')).toBeVisible();
  expect(screen.getByText('成功')).toBeVisible();
  expect(screen.getByText('最近异常')).toBeVisible();
  expect(screen.getByText(formatPlatformDateTime('2026-12-18T00:40:00Z'))).toBeVisible();
});

it('marks history-based counts as history and keeps the round result unknown', () => {
  render(<PlatformStatus status={platformStatus({
    status: 'running', loop_status: 'running', last_success_at: null, last_error_at: null, last_source_success_at: null,
    round: {
      status: 'succeeded', success_count: 4, failed_count: 1, unfinished_count: null,
      started_at: '2026-12-17T01:00:00Z', finished_at: '2026-12-17T01:05:00Z', basis: 'history',
    },
  })} />);
  expect(screen.getByText('未知')).toBeVisible();
  expect(screen.getByText('历史记录为最近时段的在线记录（可能含手动），不推断整轮')).toBeVisible();
  expect(screen.getByText('历史记录：成功 4 / 失败 1 / 未完成 —')).toBeVisible();
  expect(screen.getByText(`历史记录时间：开始 ${formatPlatformDateTime('2026-12-17T01:00:00Z')} · 完成 ${formatPlatformDateTime('2026-12-17T01:05:00Z')}`)).toBeVisible();
  expect(screen.queryByText(/^本轮：/)).toBeNull();
});

function scheduledRound(overrides: Partial<KnowledgeSyncRound> = {}): SystemStatus {
  return platformStatus({
    status: 'waiting', loop_status: 'running', last_success_at: '2026-12-17T00:00:00Z',
    last_error_at: '2026-12-18T01:00:01Z', last_source_success_at: '2026-12-18T01:00:02Z',
    round: runtimeRound('partial', {
      basis: 'persisted', round_id: 'scheduled-1', planned_count: 6, skipped_count: 1,
      success_count: 4, failed_count: 1, started_at: '2026-12-18T00:59:00Z', ...overrides,
    }),
  });
}

it.each([
  ['healthy', '健康'], ['degraded', '降级'], ['unavailable', '不可用'], ['unknown', '未知'],
] as const)('shows independent platform health %s without changing round details', (status, label) => {
  const payload = scheduledRound();
  payload.health = { status, is_stale: false, stale_after_seconds: 300, last_observed_at: payload.checked_at };
  render(<PlatformStatus status={payload} />);
  expect(screen.getByText('平台健康').closest('tr')?.querySelector('.ant-tag')).toHaveTextContent(label);
  expect(screen.getByText('数据库').closest('tr')).toHaveTextContent('正常');
  expect(screen.getByText('部分成功')).toBeVisible();
  expect(screen.getByText(formatPlatformDateTime('2026-12-18T01:00:01Z'))).toBeVisible();
});

it('does not assume healthy for a legacy response or an unrecognized health code', async () => {
  const payload = platformStatus({ status: 'running', loop_status: 'running', last_success_at: null, last_error_at: null });
  const request = vi.fn().mockResolvedValueOnce(Response.json(payload))
    .mockResolvedValueOnce(Response.json({ ...payload, health: { status: 'future' } }));
  vi.stubGlobal('fetch', request);
  render(<SystemStatusPage />);
  expect((await screen.findByText('平台健康')).closest('tr')).toHaveTextContent('未提供');
  fireEvent.click(screen.getByRole('button', { name: '刷新平台状态' }));
  await waitFor(() => expect(screen.getByText('平台健康').closest('tr')).toHaveTextContent('未知'));
  expect(screen.getByText('同步结果暂不可用')).toBeVisible();
  expect(screen.queryByText('健康')).toBeNull();
});

it('shows the last persisted round across the hour with actual counts, timestamps and independent loop state', () => {
  render(<PlatformStatus status={scheduledRound()} />);
  expect(screen.getByText('最近调度结果')).toBeVisible();
  expect(screen.getByText('部分成功')).toBeVisible();
  expect(screen.getByText('计划 6 / 跳过 1')).toBeVisible();
  expect(screen.getByText('成功 4 / 失败 1 / 未完成 0')).toBeVisible();
  expect(screen.getByText(`开始 ${formatPlatformDateTime('2026-12-18T00:59:00Z')} · 完成 ${formatPlatformDateTime('2026-12-18T01:05:00Z')}`)).toBeVisible();
  expect(screen.getByText('运行中', { selector: '.ant-tag' })).toBeVisible();
  for (const time of ['2026-12-17T00:00:00Z', '2026-12-18T01:00:01Z', '2026-12-18T01:00:02Z']) {
    expect(screen.getByText(formatPlatformDateTime(time))).toBeVisible();
  }
  expect(screen.queryByText(/历史记录|本轮：/)).toBeNull();
});

it('identifies an unfinished previous round after restart without claiming it is still running', () => {
  render(<PlatformStatus status={scheduledRound({
    status: 'unknown', finished_at: null, unfinished_count: 2, success_count: 2,
  })} />);
  expect(screen.getByText('上轮未完成')).toBeVisible();
  expect(screen.getByText('仅能确认已保存的进度，最终结果未知。')).toBeVisible();
  expect(screen.getByText('成功 2 / 失败 1 / 未完成 2')).toBeVisible();
  expect(screen.queryByText(/同步中|进行中|本轮：/)).toBeNull();
});

it('distinguishes an unknown outcome with missing counts from an interrupted round', () => {
  render(<PlatformStatus status={scheduledRound({
    status: 'unknown', finished_at: null, unfinished_count: null, skipped_count: null, planned_count: null,
  })} />);
  expect(screen.getByText('未知')).toBeVisible();
  expect(screen.getByText('成功 4 / 失败 1 / 未完成 —')).toBeVisible();
  expect(screen.queryByText(/上轮未完成|跳过 0|计划 0/)).toBeNull();
});

it('keeps all skipped sources distinct from a successful sync', () => {
  render(<PlatformStatus status={scheduledRound({
    status: 'no_records', skipped_count: 6, success_count: 0, failed_count: 0,
  })} />);
  expect(screen.getByText('无记录')).toBeVisible();
  expect(screen.getByText('计划 6 / 跳过 6')).toBeVisible();
  expect(screen.getByText('全部跳过')).toBeVisible();
  expect(screen.queryByText('成功')).toBeNull();
});

it('warns when the current runtime result was not saved, then clears it when access is withdrawn', async () => {
  const payload = scheduledRound({ basis: 'runtime', persistence_failed: true });
  const request = vi.fn().mockResolvedValueOnce(Response.json(payload))
    .mockResolvedValueOnce(Response.json(platformStatus({ status: 'waiting', loop_status: 'running',
      last_success_at: null, last_error_at: null })));
  vi.stubGlobal('fetch', request);
  render(<SystemStatusPage />);
  expect(await screen.findByText('当前结果保存未确认')).toBeVisible();
  expect(screen.getByText('计划 6 / 跳过 1')).toBeVisible();
  expect(screen.getByText('本轮：成功 4 / 失败 1 / 未完成 0')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: '刷新平台状态' }));
  expect(await screen.findByText('同步结果暂不可用')).toBeVisible();
  expect(screen.queryByText(/当前结果保存未确认|计划 6|成功 4|部分成功/)).toBeNull();
  expect(request).toHaveBeenCalledTimes(2);
});

it('shows history no_records as no records instead of unknown', () => {
  render(<PlatformStatus status={platformStatus({
    status: 'waiting', loop_status: 'running', last_success_at: null, last_error_at: null, last_source_success_at: null,
    round: {
      status: 'no_records', success_count: null, failed_count: null, unfinished_count: null,
      started_at: null, finished_at: null, basis: 'history',
    },
  })} />);
  expect(screen.getByText('无记录')).toBeVisible();
  expect(screen.queryByText('未知')).toBeNull();
  expect(screen.getByText('暂无在线同步记录')).toBeVisible();
  expect(screen.queryByText(/成功 0/)).toBeNull();
});

it('preserves scheduler status and degradation when knowledge permission omits round data', () => {
  render(<PlatformStatus status={platformStatus({
    status: 'error', loop_status: 'running', last_success_at: null, last_error_at: null,
  })} />);
  expect(screen.getByText('运行中', { selector: '.ant-tag' })).toBeVisible();
  expect(screen.getByText('同步异常')).toBeVisible();
  expect(screen.getByText('同步结果暂不可用')).toBeVisible();
  expect(screen.getByText('未知')).toBeVisible();
  expect(screen.getByText('最近单源成功')).toBeVisible();
  expect(screen.queryByText('无记录')).toBeNull();
  expect(screen.queryByText(/历史记录：/)).toBeNull();
});

it('separates latest single-source success, last whole-round success and latest error times', () => {
  const single = '2026-12-18T01:10:00Z';
  const whole = '2026-12-18T01:20:00Z';
  const failure = '2026-12-18T01:30:00Z';
  render(<PlatformStatus status={platformStatus({
    status: 'error', loop_status: 'running', last_source_success_at: single,
    last_success_at: whole, last_error_at: failure, round: runtimeRound('failed'),
  })} />);
  expect(screen.getByText('最近单源成功')).toBeVisible();
  expect(screen.getByText(formatPlatformDateTime(single))).toBeVisible();
  expect(screen.getByText('上次整轮成功')).toBeVisible();
  expect(screen.getByText(formatPlatformDateTime(whole))).toBeVisible();
  expect(screen.getByText('最近异常')).toBeVisible();
  expect(screen.getByText(formatPlatformDateTime(failure))).toBeVisible();
});

it('keeps legacy knowledge scheduler payloads compatible without inventing a round', () => {
  render(<PlatformStatus status={platformStatus({ status: 'running', last_success_at: null, last_error_at: null })} />);
  expect(screen.getAllByText('正常')).toHaveLength(2);
  expect(screen.getByText('同步结果暂不可用')).toBeVisible();
  expect(screen.queryByText(/成功 0/)).toBeNull();
});

it('retains the displayed knowledge sync result when a refresh fails', async () => {
  const payload = platformStatus({
    status: 'running', loop_status: 'running', last_source_success_at: '2026-12-18T01:10:00Z',
    last_success_at: '2026-12-18T01:20:00Z', last_error_at: null, round: runtimeRound('succeeded'),
  });
  const request = vi.fn().mockResolvedValueOnce({ ok: true, json: async () => payload })
    .mockRejectedValueOnce(new Error('刷新暂时失败'));
  vi.stubGlobal('fetch', request);
  render(<SystemStatusPage />);
  expect(await screen.findByText('成功')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: '刷新平台状态' }));
  expect(await screen.findByText('刷新暂时失败')).toBeVisible();
  expect(screen.getByText('成功')).toBeVisible();
  expect(screen.getByText('本轮：成功 2 / 失败 0 / 未完成 0')).toBeVisible();
  expect(screen.getByText('最近单源成功')).toBeVisible();
});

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
