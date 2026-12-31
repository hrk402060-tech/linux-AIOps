import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ConfigProvider } from 'antd';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { KnowledgePage } from './KnowledgePage';
import { formatPlatformDateTime } from '../utils/platformPreferences';

const summary = {
  active_version: '2026.09.03', advisory_count: 1, source_count: 9,
  domestic_source_count: 4, last_updated_at: '2026-09-03T08:00:00Z',
};
const advisory = {
  id: 'adv-1', cve_id: 'CVE-2026-1001', advisory_id: 'openEuler-SA-2026-1001',
  title: '内核权限提升漏洞', severity: 'high', os_family: 'openeuler',
  source_name: 'openEuler Security Advisories',
  vendor_url: 'https://www.openeuler.org/zh/security/security-bulletins/',
  affected_packages: [{ name: 'kernel', affected_version: '< 6.6', fixed_version: '6.6.0-95.oe2403', os_versions: ['24.03-LTS-SP4'] }],
  published_at: '2026-09-01T08:00:00Z', updated_at: '2026-09-03T08:00:00Z',
};
const sources = [
  { id: 'cnvd', name: 'CNVD', provider: 'CNCERT', sync_mode: 'offline_package', priority: 50, enabled: true, online_url: null, schedule: null, last_sync_at: null },
  { id: 'oe', name: 'openEuler Security Advisories', provider: 'openEuler', sync_mode: 'vendor_official_api', priority: 10, enabled: true, online_url: 'https://www.openeuler.org/api-cve/', schedule: '0 2 * * *', last_sync_at: null },
];
const coverage = {
  is_complete: false,
  completeness_note: '当前知识库仅覆盖已成功发布的数据源，不代表所有 Linux 漏洞。',
  publication_policy: 'stage_validate_publish',
  failure_policy: 'retain_active_release_and_alert',
  critical_check_interval_hours: 4,
  sources: [
    { source_id: 'oe', source_name: 'openEuler Security Advisories', provider: 'openEuler', os_families: ['openeuler'], sync_mode: 'vendor_official_api', advisory_count: 1, latest_advisory_at: '2026-09-03T08:00:00Z', last_success_at: '2026-09-03T08:00:00Z', latest_sync_status: 'completed', health: 'healthy', is_stale: false, has_alert: false, stale_after_hours: 48, daily_schedule: '0 2 * * *', critical_check_interval_hours: 4 },
    { source_id: 'cnvd', source_name: 'CNVD', provider: 'CNCERT', os_families: ['other'], sync_mode: 'offline_package', advisory_count: 0, latest_advisory_at: null, last_success_at: null, latest_sync_status: null, health: 'never_synced', is_stale: true, has_alert: true, stale_after_hours: 720, daily_schedule: null, critical_check_interval_hours: null },
  ],
};
const releases = [{
  id: 'release-1', version: '2026.09.03', name: 'openEuler 公告', package_id: 'pkg-1',
  source_name: 'openEuler Security Advisories', signature_key_id: 'vendor-key',
  content_sha256: 'a'.repeat(64), advisory_count: 1, status: 'active',
  created_at: '2026-09-03T08:00:00Z', activated_at: '2026-09-03T08:00:00Z',
}];
const backfills = [{
  id: 'backfill-1', source_id: 'oe', status: 'failed', current_page: 12, total_pages: 846,
  batch_size: 10, delay_seconds: 2, processed_notices: 110, published_advisories: 1350,
  progress: 1, error_message: '官方接口连接失败', last_release_id: 'release-1',
  started_at: '2026-09-07T08:00:00Z', finished_at: '2026-09-07T08:12:00Z',
  created_at: '2026-09-07T08:00:00Z', updated_at: '2026-09-07T08:12:00Z',
}];

function response(body: unknown, status = 200) {
  return { ok: status >= 200 && status < 300, status, json: async () => body };
}

describe('KnowledgePage', () => {
  beforeEach(() => {
    sessionStorage.setItem('sentinel-session-token', 'test-token');
    const bodies: Record<string, unknown> = {
      summary, coverage, advisories: [advisory], sources, releases, 'sync-runs': [], backfills,
    };
    vi.stubGlobal('fetch', vi.fn(async (url: string) => response(bodies[url.split('/').at(-1)!])));
  });

  afterEach(() => { vi.useRealTimers(); sessionStorage.clear(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

  const previous = {
    id: 'before', source_id: 'oe', source_name: '记录甲', mode: 'online', status: 'failed',
    started_at: '2026-12-30T17:59:59Z', finished_at: '2026-12-30T18:00:33Z', message: '上次失败',
  };
  const recovered = {
    ...previous, id: 'after', started_at: '2026-12-30T21:59:59Z', finished_at: '2026-12-30T22:00:10Z',
    status: 'completed', message: '最近一次成功',
  };
  const tick = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

  it('silently refreshes settled records, preserves failure history and stops on leaving the tab', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const network = vi.mocked(fetch);
    const original = network.getMockImplementation()!;
    const list = vi.fn()
      .mockResolvedValueOnce(Response.json([previous]))
      .mockResolvedValueOnce(Response.json({ detail: '读取受限' }, { status: 429 }))
      .mockImplementation(async () => Response.json([recovered, previous]));
    network.mockImplementation((url, init) => String(url).endsWith('/sync-runs') ? list() : original(url, init));
    render(<KnowledgePage />);
    fireEvent.click(screen.getByRole('tab', { name: '同步记录' }));
    await screen.findByText('上次失败');
    await tick(29_999);
    expect(list).toHaveBeenCalledTimes(1);
    await tick(1);
    expect(list).toHaveBeenCalledTimes(2);
    expect(screen.getByText('读取受限')).toBeVisible();
    expect(screen.getByText('上次失败')).toBeVisible();
    await tick(30_000);
    expect(screen.getByText('最近一次成功')).toBeVisible();
    expect(screen.getByText('上次失败')).toBeVisible();
    expect(screen.queryByText('读取受限')).toBeNull();
    fireEvent.click(screen.getByRole('tab', { name: '覆盖状态' }));
    await tick(60_000);
    expect(list).toHaveBeenCalledTimes(3);
    expect(network.mock.calls.every(([, init]) => (init?.method ?? 'GET') === 'GET')).toBe(true);
  });

  it('revalidates coverage when a run finishes and clears records when permissions are revoked', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const network = vi.mocked(fetch);
    const original = network.getMockImplementation()!;
    let done = false;
    let denied = false;
    network.mockImplementation(async (url, init) => {
      if (String(url).endsWith('/coverage') && !done) return Response.json({
        ...coverage, sources: [{ ...coverage.sources[0], health: 'failed', latest_sync_status: 'failed' }],
      });
      if (String(url).endsWith('/sync-runs')) {
        if (denied) return Response.json({ detail: '查看权限已收回' }, { status: 403 });
        return Response.json([done ? recovered : { ...recovered, status: 'running', message: '尚未完成', finished_at: null }]);
      }
      return original(url, init);
    });
    render(<KnowledgePage />);
    await screen.findByText('同步失败');
    fireEvent.click(screen.getByRole('tab', { name: '同步记录' }));
    await screen.findByText('尚未完成');
    done = true;
    await tick(5000);
    expect(screen.getByText('最近一次成功')).toBeVisible();
    expect(network.mock.calls.filter(([url]) => String(url).endsWith('/coverage'))).toHaveLength(2);
    fireEvent.click(screen.getByRole('tab', { name: '覆盖状态' }));
    expect(await screen.findByText('正常')).toBeVisible();
    expect(screen.queryByText('同步失败')).toBeNull();
    fireEvent.click(screen.getByRole('tab', { name: '同步记录' }));
    await screen.findByText('最近一次成功');
    denied = true;
    await tick(30_000);
    expect(screen.getByText('查看权限已收回')).toBeVisible();
    expect(screen.queryByText('最近一次成功')).toBeNull();
    expect(network.mock.calls.every(([, init]) => (init?.method ?? 'GET') === 'GET')).toBe(true);
  });

  it('shows start and finish times to the second in platform time and never assumes an unknown status is running', async () => {
    const network = vi.mocked(fetch);
    const original = network.getMockImplementation()!;
    network.mockImplementation(async (url, init) => String(url).endsWith('/sync-runs')
      ? Response.json([recovered, { ...previous, status: 'unknown', started_at: 'invalid', finished_at: null }]) : original(url, init));
    render(<KnowledgePage />);
    fireEvent.click(screen.getByRole('tab', { name: '同步记录' }));
    await screen.findByText('最近一次成功');
    expect(screen.getByRole('columnheader', { name: '完成时间' })).toBeVisible();
    expect(screen.getByText(formatPlatformDateTime(recovered.started_at))).toBeVisible();
    expect(screen.getByText(formatPlatformDateTime(recovered.finished_at))).toBeVisible();
    expect(screen.getByText('未知')).toBeVisible();
    expect(screen.queryByText('Invalid Date')).toBeNull();
    expect(screen.queryByText('进行中')).toBeNull();
  });

  it('submits once per source and revalidates failed syncs without clearing last success', async () => {
    const timeout = vi.spyOn(AbortSignal, 'timeout');
    const network = vi.mocked(fetch);
    const original = network.getMockImplementation()!;
    let finish!: (value: Response) => void;
    let failed = false;
    network.mockImplementation(async (url, options) => {
      if (options?.method === 'POST') return new Promise<Response>(resolve => { finish = resolve; });
      if (failed && String(url).endsWith('/coverage')) return Response.json({
        ...coverage, sources: [{ ...coverage.sources[0], health: 'failed', latest_sync_status: 'failed' }],
      });
      return original(url, options);
    });
    render(<KnowledgePage />);
    fireEvent.click(screen.getByRole('tab', { name: '数据源' }));
    const action = await screen.findByRole('button', { name: '同步 openEuler Security Advisories' });
    fireEvent.click(action);
    fireEvent.click(action);
    expect(network.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(1);
    expect(timeout).toHaveBeenCalledWith(110_000);
    failed = true;
    finish(Response.json({ detail: '官方接口连接超时' }, { status: 422 }));
    await screen.findByText('官方接口连接超时');
    await waitFor(() => expect(action).toBeEnabled());
    fireEvent.click(screen.getByRole('tab', { name: '覆盖状态' }));
    await screen.findByText('同步失败');
    expect(screen.getByText('2026.09.03')).toBeInTheDocument();
  });

  it('does not repeat a timed out write or claim a definitive result', async () => {
    const network = vi.mocked(fetch);
    const original = network.getMockImplementation()!;
    network.mockImplementation(async (url, options) => {
      if (options?.method === 'POST') throw new DOMException('Timeout', 'TimeoutError');
      return original(url, options);
    });
    render(<KnowledgePage />);
    fireEvent.click(screen.getByRole('tab', { name: '数据源' }));
    fireEvent.click(await screen.findByRole('button', { name: '同步 openEuler Security Advisories' }));
    await screen.findByText(/同步结果待确认/);
    expect(network.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(1);
    expect(network.mock.calls.filter(([url]) => String(url).endsWith('/coverage'))).toHaveLength(2);
  });

  it('shows real summaries while coverage is pending and loads other tabs on demand', async () => {
    vi.mocked(fetch).mockImplementation(async input => String(input).endsWith('/summary')
      ? new Response(JSON.stringify(summary)) : new Promise<Response>(() => undefined));
    render(<KnowledgePage />);
    expect(screen.queryByText('未发布')).not.toBeInTheDocument();
    expect(screen.queryAllByText('0')).toHaveLength(0);
    expect(await screen.findByText('2026.09.03')).toBeInTheDocument();
    expect(vi.mocked(fetch).mock.calls.map(([url]) => url).sort()).toEqual([
      '/api/v1/knowledge/coverage', '/api/v1/knowledge/summary',
    ]);
  });

  it('restores the active tab and filters, but hides rows on permission loss', async () => {
    const view = render(<KnowledgePage />);
    fireEvent.click(screen.getByRole('tab', { name: '公告库' }));
    await screen.findByText('CVE-2026-1001');
    fireEvent.change(screen.getByPlaceholderText('搜索 CVE、公告号、标题或来源'), { target: { value: '1001' } });
    view.unmount();
    vi.mocked(fetch).mockImplementation(async () => new Response('{"detail":"未授权"}', { status: 403 }));
    render(<KnowledgePage />);
    expect(screen.getByDisplayValue('1001')).toBeInTheDocument();
    expect(screen.getByText('CVE-2026-1001')).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('刷新'));
    await screen.findByText(/未授权/);
    expect(screen.queryByText('CVE-2026-1001')).not.toBeInTheDocument();
  });

  it('shows the active vendor advisory evidence', async () => {
    render(<ConfigProvider><KnowledgePage /></ConfigProvider>);

    await screen.findByText(/当前知识库仅覆盖已成功发布的数据源/);
    await userEvent.click(screen.getByRole('tab', { name: '公告库' }));
    expect(await screen.findByText('CVE-2026-1001')).toBeInTheDocument();
    expect(screen.getByText('openEuler-SA-2026-1001')).toBeInTheDocument();
    expect(screen.getByText(/6\.6\.0-95\.oe2403/)).toBeInTheDocument();
    expect(screen.getByText(/适用：24\.03-LTS-SP4/)).toBeInTheDocument();
    expect(screen.getByText('2026.09.03')).toBeInTheDocument();
  });

  it('enables the official openEuler synchronization action', async () => {
    render(<ConfigProvider><KnowledgePage /></ConfigProvider>);
    await screen.findByText(/当前知识库仅覆盖已成功发布的数据源/);

    await userEvent.click(screen.getByRole('tab', { name: '数据源' }));

    expect(screen.getByText('官方 HTTPS 接口')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '同步 openEuler Security Advisories' })).toBeEnabled();
  });

  it('marks CNVD as offline package first', async () => {
    render(<ConfigProvider><KnowledgePage /></ConfigProvider>);
    await screen.findByText(/当前知识库仅覆盖已成功发布的数据源/);

    await userEvent.click(screen.getByRole('tab', { name: '数据源' }));
    expect((await screen.findAllByText('CNVD')).length).toBeGreaterThan(0);
    expect(screen.getAllByText('离线签名包').length).toBeGreaterThan(0);
    expect(screen.queryByRole('button', { name: '同步 CNVD' })).not.toBeInTheDocument();
  });

  it('discloses incomplete coverage and source freshness', async () => {
    render(<ConfigProvider><KnowledgePage /></ConfigProvider>);

    expect(await screen.findByText(/当前知识库仅覆盖已成功发布的数据源/)).toBeInTheDocument();
    expect(screen.getByText('openEuler Security Advisories')).toBeInTheDocument();
    expect(screen.getByText('从未同步')).toBeInTheDocument();
    expect(screen.getByText('每日 02:00')).toBeInTheDocument();
    expect(screen.getAllByText(/每 4 小时/).length).toBeGreaterThan(0);
  });

  it('opens the signed package import form', async () => {
    render(<ConfigProvider><KnowledgePage /></ConfigProvider>);
    await screen.findByText(/当前知识库仅覆盖已成功发布的数据源/);

    await userEvent.click(screen.getByRole('button', { name: '导入签名包' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByLabelText('漏洞数据包')).toBeInTheDocument();
    expect(within(dialog).getByLabelText('签名文件')).toBeInTheDocument();
    expect(within(dialog).getByLabelText('可信密钥标识')).toBeInTheDocument();
  });

  it('shows resumable openEuler historical backfill progress', async () => {
    render(<ConfigProvider><KnowledgePage /></ConfigProvider>);
    await screen.findByText(/当前知识库仅覆盖已成功发布的数据源/);

    await userEvent.click(screen.getByRole('tab', { name: '历史回填' }));

    expect(screen.getByText('110 / 8460 条公告')).toBeInTheDocument();
    expect(screen.getByText('1350 条 CVE')).toBeInTheDocument();
    expect(screen.getByText('官方接口连接失败')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '续跑历史回填' })).toBeEnabled();
  });
});
