import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { getProbePolicy, getProbes, saveProbeSchedule, type HttpProbe } from '../api/probes';
import { ProbesPage } from './ProbesPage';

vi.mock('../api/cmdb', () => ({ getCmdbTree: vi.fn().mockResolvedValue({ businesses: [] }) }));
vi.mock('../api/probes', () => ({
  getProbePolicy: vi.fn(), getProbes: vi.fn(), saveProbeSchedule: vi.fn(),
}));
const user = { id: 'admin', username: 'admin', display_name: '值班', role: 'admin' as const, enabled: true,
  must_change_password: false, created_at: '', last_login_at: null };
const target: HttpProbe = {
  id: 'p', name: '订单接口', service_id: 's', service_name: '订单服务', asset_id: 'a', asset_name: 'api-01',
  api_id: null, url: 'https://orders.example.test/ready', method: 'HEAD', expected_status: 200, timeout_seconds: 5,
  enabled: true, created_at: '', latest_result: null, current_status: 'unobserved',
  schedule: { interval_minutes: 3, version: 9, next_at: '2027-01-01T02:04:00Z', last_status: 'pending' },
};

describe('API 定时拨测', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(getProbePolicy).mockResolvedValue({ allowed_cidrs: ['192.0.2.40/32'] });
    vi.mocked(getProbes).mockResolvedValue({ items: [target], total: 1 });
  });
  it('shows the schedule, sends the reviewed version once and reports conflicts', async () => {
    vi.mocked(saveProbeSchedule).mockRejectedValue(new Error('定时计划已变更，请刷新'));
    render(<ProbesPage currentUser={user} />);
    expect(await screen.findByText('每 3 分钟')).toBeVisible();
    fireEvent.click(await screen.findByRole('button', { name: '定时 订单接口' }));
    const box = within(await screen.findByRole('dialog', { name: '定时拨测' }));
    fireEvent.change(box.getByRole('spinbutton'), { target: { value: '7' } });
    fireEvent.click(box.getByRole('button', { name: '保存计划' }));
    await box.findByText('定时计划已变更，请刷新');
    expect(saveProbeSchedule).toHaveBeenCalledExactlyOnceWith('p', 7, 9);
  });
  it('can stop even when the allowlist has been withdrawn', async () => {
    vi.mocked(getProbePolicy).mockResolvedValue({ allowed_cidrs: [] });
    render(<ProbesPage currentUser={user} />);
    fireEvent.click(await screen.findByRole('button', { name: '定时 订单接口' }));
    const box = within(await screen.findByRole('dialog', { name: '定时拨测' }));
    fireEvent.click(box.getByRole('switch'));
    fireEvent.click(box.getByRole('button', { name: '保存计划' }));
    await waitFor(() => expect(saveProbeSchedule).toHaveBeenCalledExactlyOnceWith('p', null, 9));
  });
  it('dismisses the editor on revocation', async () => {
    const view = render(<ProbesPage currentUser={user} />);
    fireEvent.click(await screen.findByRole('button', { name: '定时 订单接口' }));
    await screen.findByRole('dialog', { name: '定时拨测' });
    view.rerender(<ProbesPage currentUser={{ ...user, role: 'auditor' }} />);
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(screen.queryByRole('button', { name: '定时 订单接口' })).toBeNull();
    expect(saveProbeSchedule).not.toHaveBeenCalled();
  });
});
