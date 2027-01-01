import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { Management } from './Management';

const basic = { platform_name: '管理中心测试站', timezone: 'UTC', display_density: 'comfortable' };
const status = {
  status: 'healthy', database: 'ok', schema_revision: 'schema-test', checked_at: '2027-01-01T00:00:00Z',
  relocation: { source_suffix: 'aaaa1234', tables: 84, rows: 10, artifacts: 1,
    backed_up_at: '2026-12-01T00:00:00Z', restored_at: '2026-12-31T22:01:03Z' },
};
const database = {
  writable: true, in_recovery: false, synchronous_standbys: 0, streaming_standbys: 2, synchronous_commit: 'remote_apply',
};
const sample = { checked_at: '2027-01-01T00:01:06Z', replica: { id: 'ab0123ef', api_healthy: true },
  evidence: 'database', database };
const reply = (data: unknown, code = 200): Response => new Response(JSON.stringify(data), { status: code });
function mount(load: (init: RequestInit) => Response | Promise<Response>, role = 'admin') {
  const availability = vi.fn(load);
  const requests: string[] = [];
  const account = { id: 'qa', username: 'owner', role, enabled: true, permissions: ['system:read'] };
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
    requests.push(`${init.method} ${url}`);
    switch (url) {
      case '/api/v1/auth/me': return reply(account);
      case '/api/v1/system/settings': return reply({ basic, revisions: { basic: 'r1' } });
      case '/api/v1/system/preferences': return reply(basic);
      case '/api/v1/system/status': return reply(status);
      case '/api/v1/system/availability': return availability(init);
      default: return reply({}, 404);
    }
  }));
  const view = render(<Management />);
  return { availability, requests, account, view };
}

afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });
const section = () => within(screen.getByRole('region', { name: '高可用状态' }));
const refresh = () => fireEvent.click(screen.getByLabelText('刷新高可用状态'));

it('keeps status and relocation independent of slow availability and shows only the observed replica and database', async () => {
  let finish!: (res: Response) => void;
  const pending = new Promise<Response>(resolve => { finish = resolve; });
  const { requests } = mount(() => pending);
  await screen.findByText('aaaa1234');
  expect(requests).toContain('GET /api/v1/system/availability');
  expect(section().queryByText('0')).toBeNull();
  await act(async () => finish(reply(sample)));
  const panel = section();
  for (const value of ['当前响应副本', 'ab0123ef', '可写', '未处于恢复模式', '同步备库数', '0', '流复制备库数',
    '2', 'remote_apply', '2027/1/1 00:01:06']) expect(panel.getByText(value)).toBeInTheDocument();
  expect(panel.queryByText(/在线副本|高可用已|切换成功/)).toBeNull();
});

it('distinguishes restricted replication metrics from verified zeros and unhealthy states', async () => {
  mount(() => reply({ ...sample, evidence: 'limited', replica: { ...sample.replica, api_healthy: false },
    database: { writable: false, in_recovery: true, synchronous_standbys: null,
      streaming_standbys: null, synchronous_commit: null } }));
  await screen.findByText('aaaa1234');
  expect(section().getAllByText('当前权限无法核验')).toHaveLength(3);
  for (const value of ['不可写', '恢复中', '异常']) expect(section().getByText(value)).toBeInTheDocument();
  expect(section().queryByText(/^(0|已通过)$/)).toBeNull();
});

it('never loads availability for a delegated status reader', async () => {
  const { availability } = mount(() => reply(sample), 'auditor');
  await screen.findByText('aaaa1234');
  expect(availability).not.toHaveBeenCalled();
  expect(screen.queryByText('高可用状态')).toBeNull();
});

it('hides the optional region on a legacy endpoint without changing the status view', async () => {
  const { availability } = mount(() => reply({}, 404));
  await screen.findByText('aaaa1234');
  expect(availability).toHaveBeenCalledOnce();
  expect(screen.queryByText(/高可用状态|记录不存在/)).toBeNull();
});

it('retains the last good read on failure, retries independently, and clears only this domain on 403', async () => {
  let code = 200;
  const { requests } = mount(() => reply(sample, code));
  await screen.findByText('aaaa1234');
  expect(section().getByText('ab0123ef')).toBeInTheDocument();
  code = 503;
  refresh();
  await screen.findByText('高可用状态刷新失败，已保留上次数据');
  expect(section().getByText('ab0123ef')).toBeInTheDocument();
  code = 200;
  fireEvent.click(section().getByRole('button', { name: /重\s*试/ }));
  await waitFor(() => expect(screen.queryByText(/高可用状态刷新失败/)).toBeNull());
  code = 403;
  refresh();
  await waitFor(() => expect(screen.queryByText('ab0123ef')).toBeNull());
  expect(screen.getByText('aaaa1234')).toBeInTheDocument();
  expect(screen.getByText(basic.platform_name)).toBeInTheDocument();
  expect(requests.filter(key => key.endsWith('/status'))).toHaveLength(1);
});

it('cancels a late refresh when an administrator becomes an ordinary status reader', async () => {
  let finish!: (res: Response) => void;
  let signal: AbortSignal | null | undefined;
  const pending = new Promise<Response>(resolve => { finish = resolve; });
  const { availability, account } = mount(() => reply(sample));
  await screen.findByText('aaaa1234');
  availability.mockImplementationOnce(init => { signal = init.signal; return pending; });
  refresh();
  expect(screen.getByText('ab0123ef')).toBeInTheDocument();
  account.role = 'operator';
  act(() => window.dispatchEvent(new Event('focus')));
  await screen.findByText('运维员');
  expect(signal?.aborted).toBe(true);
  await act(async () => finish(reply(sample)));
  expect(screen.queryByText('高可用状态')).toBeNull();
  expect(screen.queryByText('ab0123ef')).toBeNull();
  expect(availability).toHaveBeenCalledTimes(2);
});

it('polls visible availability every 30 seconds and suspends hidden and unmounted queries', async () => {
  vi.useFakeTimers();
  const { availability, view } = mount(() => reply(sample));
  const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
  await advance(0);
  expect(availability).toHaveBeenCalledOnce();
  await advance(29_999);
  expect(availability).toHaveBeenCalledOnce();
  await advance(1);
  expect(availability).toHaveBeenCalledTimes(2);
  const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(true);
  await advance(60_000);
  expect(availability).toHaveBeenCalledTimes(2);
  hidden.mockReturnValue(false);
  await act(async () => document.dispatchEvent(new Event('visibilitychange')));
  expect(availability).toHaveBeenCalledTimes(3);
  view.unmount();
  await advance(60_000);
  expect(availability).toHaveBeenCalledTimes(3);
});

it('handles an invalid count without presenting a false healthy snapshot or breaking platform status', async () => {
  mount(() => reply({ ...sample, database: { ...database, streaming_standbys: -1 } }));
  await screen.findByText('aaaa1234');
  expect(screen.getByText('高可用状态读取失败')).toBeInTheDocument();
  expect(screen.queryByText('ab0123ef')).toBeNull();
});
