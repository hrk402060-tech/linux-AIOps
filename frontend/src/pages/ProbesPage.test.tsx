import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ProbesPage } from './ProbesPage';
import { getProbePolicy, getProbes, getProbeResults, runProbe, updateProbePolicy, type HttpProbe, type ProbeResult } from '../api/probes';
import { getCmdbTree } from '../api/cmdb';
import { formatPlatformDateTime } from '../utils/platformPreferences';
import { readResource } from '../hooks/resourceStore';

vi.mock('../api/cmdb', () => ({ getCmdbTree: vi.fn().mockResolvedValue({ businesses: [] }) }));
vi.mock('../api/probes', () => ({
  getProbePolicy: vi.fn().mockResolvedValue({ allowed_cidrs: [] }),
  getProbes: vi.fn(), getProbeResults: vi.fn(), runProbe: vi.fn(), createProbe: vi.fn(), updateProbe: vi.fn(), updateProbePolicy: vi.fn(),
}));
const currentUser = { id: 'u', username: 'admin', display_name: '管理员', role: 'admin' as const, enabled: true, must_change_password: false, created_at: '', last_login_at: null };
const target: HttpProbe = { id: 'p', name: 'API 健康', service_id: 's', service_name: '订单服务', asset_id: 'a', asset_name: 'api-01', api_id: null, url: 'http://192.0.2.40/health', method: 'HEAD', expected_status: 200, timeout_seconds: 5, enabled: true, created_at: '', latest_result: null, current_status: 'unobserved' };
const lastSuccess: ProbeResult = {
  id: 'r', probe_id: 'p', status: 'healthy', http_status: 200, latency_ms: 14,
  checked_at: '2026-11-08T04:08:00Z', error_message: null, error_code: null,
  config_snapshot: { url: target.url, method: target.method, expected_status: 200 },
  operator_username: 'operator', trace_id: 'fixture-trace', business_id: 'b', application_id: 'app',
  service_id: 's', asset_id: 'a', api_id: null, url: target.url, method: target.method, expected_status: 200,
};

describe('ProbesPage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(getProbePolicy).mockResolvedValue({ allowed_cidrs: ['192.0.2.0/24'], configured: true, source: '平台配置' });
    vi.mocked(getCmdbTree).mockResolvedValue({ businesses: [] });
  });
  it('restores display fields but never reuses history evidence or policy to enable checks', async () => {
    vi.mocked(getProbes).mockResolvedValue({ items: [{ ...target, latest_result: lastSuccess }], total: 1 });
    const first = render(<ProbesPage currentUser={currentUser} />);
    await screen.findByText('API 健康');
    first.unmount();
    const cached = JSON.stringify(readResource(['probes', 'list', null, 1]));
    expect(cached).not.toContain('fixture-trace');
    expect(cached).not.toContain('config_snapshot');
    vi.mocked(getProbePolicy).mockReturnValueOnce(new Promise(() => undefined));
    render(<ProbesPage currentUser={currentUser} />);
    expect(screen.getByText('API 健康')).toBeVisible();
    expect(screen.getByRole('button', { name: '检查 API 健康' })).toBeDisabled();
    expect(getProbes).toHaveBeenCalledTimes(1);
    expect(getProbePolicy).toHaveBeenCalledTimes(2);
    expect(runProbe).not.toHaveBeenCalled();
  });
  it('separates current health from historical outcome and execution time', async () => {
    const failed: ProbeResult = { ...lastSuccess, status: 'unhealthy', http_status: 503 };
    const targets: HttpProbe[] = [
      { ...target, id: 'fresh', name: '新鲜成功', current_status: 'healthy', latest_result: lastSuccess },
      { ...target, id: 'failed', name: '新鲜失败', current_status: 'failed', latest_result: failed },
      { ...target, id: 'stale', name: 'Jenkins HTTP 健康检查', current_status: 'stale', latest_result: lastSuccess },
      { ...target, id: 'disabled', name: '停用目标', enabled: false, current_status: 'disabled', latest_result: lastSuccess },
      { ...target, id: 'changed', name: '配置有变', current_reason_code: 'config_changed', latest_result: lastSuccess },
      { ...target, id: 'never', name: '全新目标' },
    ];
    vi.mocked(getProbes).mockResolvedValue({ items: targets, total: targets.length });
    render(<ProbesPage currentUser={currentUser} />);
    await screen.findByRole('columnheader', { name: '当前状态' });
    const cases = [
      ['新鲜成功', '通过', '上次通过'],
      ['新鲜失败', '失败', '上次失败'],
      ['Jenkins HTTP 健康检查', '已过期', '上次通过'],
      ['停用目标', '已停用', '上次通过'],
      ['配置有变', '配置已变更', '上次通过'],
      ['全新目标', '未检查', '—'],
    ];
    for (const [name, state, outcome] of cases) {
      const row = within(screen.getByText(name).closest('tr')!);
      const cells = row.getAllByRole('cell');
      expect(cells[3]).toHaveTextContent(state);
      expect(cells[4]).toHaveTextContent(outcome);
      expect(cells[5]).toHaveTextContent(name === '全新目标'
        ? '—' : formatPlatformDateTime(lastSuccess.checked_at, { hour12: false }));
    }
  });
  it('runs only on human action and shows append-only history', async () => {
    vi.mocked(getProbes).mockResolvedValue({ items: [target], total: 1 });
    vi.mocked(runProbe).mockResolvedValue({ id: 'r' } as Awaited<ReturnType<typeof runProbe>>);
    vi.mocked(getProbeResults).mockResolvedValue({ items: [], total: 0 });
    render(<ProbesPage currentUser={currentUser} />);
    expect(await screen.findByText('API 健康')).toBeInTheDocument();
    expect(runProbe).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole('button', { name: '检查 API 健康' }));
    expect(runProbe).toHaveBeenCalledWith('p');
    await userEvent.click(screen.getByRole('button', { name: '历史 API 健康' }));
    expect(getProbeResults).toHaveBeenCalledWith('p', 1, expect.any(AbortSignal));
    expect((await screen.findAllByText('检查历史')).some((entry) => entry.classList.contains('ant-drawer-title'))).toBe(true);
  }, 15000);
  it('service_health: opens the precise history even when the target is not on the first list page', async () => {
    vi.mocked(getProbes).mockResolvedValue({ items: [], total: 12 });
    vi.mocked(getProbeResults).mockResolvedValue({ items: [], total: 0 });
    render(<ProbesPage currentUser={currentUser} initialServiceId="service-selected"
      initialProbe={{ id: 'probe-page-2', name: '指定健康检查' }} />);
    await waitFor(() => expect(getProbeResults).toHaveBeenCalledWith('probe-page-2', 1, expect.any(AbortSignal)));
    expect(getProbes).toHaveBeenCalledWith('service-selected', 1, expect.any(AbortSignal));
    expect(screen.getByText('指定健康检查')).toBeInTheDocument();
    expect(runProbe).not.toHaveBeenCalled();
  });
  it('keeps auditors read-only without a policy explanation banner', async () => {
    vi.mocked(getProbePolicy).mockResolvedValue({ allowed_cidrs: [], configured: false, source: '平台配置' });
    vi.mocked(getProbes).mockResolvedValue({ items: [target], total: 1 });
    render(<ProbesPage currentUser={{ ...currentUser, role: 'auditor' }} />);
    expect(await screen.findByText('API 健康')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '检查 API 健康' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '新增目标' })).toBeDisabled();
    expect(screen.queryByText(/未配置批准网段/)).not.toBeInTheDocument();
  });
  it('shows load failures without claiming healthy service', async () => {
    vi.mocked(getProbes).mockRejectedValue(new Error('连接失败'));
    render(<ProbesPage currentUser={currentUser} />);
    expect((await screen.findAllByText('连接失败')).length).toBeGreaterThan(0);
  });
  it('lets administrators configure the approved probe networks in the page', async () => {
    vi.mocked(getProbePolicy).mockResolvedValue({ allowed_cidrs: [], configured: false, source: '环境变量' });
    vi.mocked(getProbes).mockResolvedValue({ items: [], total: 0 });
    vi.mocked(updateProbePolicy).mockResolvedValue({ allowed_cidrs: ['192.0.2.0/24'], configured: true, source: '平台配置' });
    render(<ProbesPage currentUser={currentUser} />);
    await screen.findByRole('button', { name: '批准网段' });
    await userEvent.click(screen.getByRole('button', { name: '批准网段' }));
    await userEvent.type(screen.getByRole('textbox', { name: '批准网段' }), '192.0.2.0/24');
    await userEvent.click(screen.getByRole('button', { name: '保存配置' }));
    expect(updateProbePolicy).toHaveBeenCalledWith('192.0.2.0/24');
    expect(screen.queryByText(/批准网段：192\.0\.2\.0\/24/)).not.toBeInTheDocument();
  });
  it('does not mistake an unreadable policy for an empty allowlist', async () => {
    vi.mocked(getProbes).mockResolvedValue({ items: [target], total: 1 });
    vi.mocked(getProbePolicy).mockRejectedValue(new Error('配置读取失败'));
    render(<ProbesPage currentUser={currentUser} />);
    await screen.findByText('批准网段读取失败');
    expect(screen.queryByText(/未配置批准网段/)).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '新增目标' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '检查 API 健康' })).toBeDisabled();
    expect(screen.queryByRole('button', { name: '批准网段' })).not.toBeInTheDocument();
    expect(updateProbePolicy).not.toHaveBeenCalled();
    vi.mocked(getProbePolicy).mockResolvedValue({ allowed_cidrs: ['192.0.2.0/24'], configured: true, source: '平台配置' });
    await userEvent.click(screen.getByRole('button', { name: '重试读取批准网段' }));
    expect(await screen.findByRole('button', { name: '批准网段' })).toBeEnabled();
    expect(screen.getByRole('button', { name: '检查 API 健康' })).toBeEnabled();
  });
  it('loads the policy independently when catalog loading fails', async () => {
    vi.mocked(getProbes).mockResolvedValue({ items: [], total: 0 });
    vi.mocked(getCmdbTree).mockRejectedValue(new Error('业务服务暂时不可用'));
    render(<ProbesPage currentUser={currentUser} />);
    expect(await screen.findByRole('button', { name: '批准网段' })).toBeEnabled();
  });
  it('revokes create and run controls after clearing the allowlist', async () => {
    vi.mocked(getProbes).mockResolvedValue({ items: [target], total: 1 });
    vi.mocked(updateProbePolicy).mockResolvedValue({ allowed_cidrs: [], configured: false, source: '平台配置' });
    render(<ProbesPage currentUser={currentUser} />);
    await screen.findByRole('button', { name: '批准网段' });
    await userEvent.click(screen.getByRole('button', { name: '批准网段' }));
    await userEvent.clear(screen.getByRole('textbox', { name: '批准网段' }));
    await userEvent.click(screen.getByRole('button', { name: '保存配置' }));
    await waitFor(() => expect(screen.getByRole('button', { name: '检查 API 健康' })).toBeDisabled());
    expect(screen.getByRole('button', { name: '新增目标' })).toBeDisabled();
    expect(runProbe).not.toHaveBeenCalled();
  }, 20000);
});
