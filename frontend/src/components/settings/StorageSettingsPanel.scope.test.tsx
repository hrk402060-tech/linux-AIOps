import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { ConfigProvider } from 'antd';
import { beforeEach, expect, it, vi } from 'vitest';
import { apiFetch } from '../../api/client';
import { StorageSettingsPanel } from './StorageSettingsPanel';

vi.mock('../../api/client', async importOriginal => ({
  ...await importOriginal<typeof import('../../api/client')>(), apiFetch: vi.fn(),
}));

const base = '/api/v1/system/data-jobs';
const preview = (scope: string, days = 365) => ({
  scope, retention_days: days, cutoff_at: new Date(Date.now() - days * 86400000).toISOString(),
  confirmation_token: 'a'.repeat(64), expires_at: new Date(Date.now() + 300000).toISOString(),
  counts: [{ resource: scope, label: `预览：${scope}`, count: 7 }], total: 7,
});
const select = (name: string) => fireEvent.click(screen.getByRole('radio', { name }));
const days = () => screen.getByLabelText('本次保留天数');
const enterDays = (value: string) => fireEvent.change(days(), { target: { value } });
const confirmation = () => screen.getByLabelText('输入 delete 确认清理');
const confirm = () => fireEvent.change(confirmation(), { target: { value: 'delete' } });
const submit = () => screen.getByRole('button', { name: '执行清理' });
const inspect = () => screen.getByRole('button', { name: '统计清理范围' });
const writes = () => vi.mocked(apiFetch).mock.calls.filter(([, init]) => init?.method === 'POST');

beforeEach(async () => {
  vi.resetAllMocks();
  vi.mocked(apiFetch).mockResolvedValueOnce(Response.json({ items: [], total: 0 }));
  render(<ConfigProvider theme={{ token: { motion: false } }}><StorageSettingsPanel tab="cleanup" /></ConfigProvider>);
  await screen.findByText('暂无数据任务');
});

it('旧监控接口无参数；忽略新范围的旧服务不能确认清理', async () => {
  const legacy = { ...preview('monitoring_snapshots', 30), scope: undefined };
  expect(screen.getByRole('radio', { name: '服务器监控历史' })).toBeChecked();
  vi.mocked(apiFetch).mockResolvedValueOnce(Response.json(legacy));
  fireEvent.click(inspect());
  await screen.findByText('预览：monitoring_snapshots');
  expect(apiFetch).toHaveBeenLastCalledWith(`${base}/preview`, expect.objectContaining({ cache: 'no-store' }));
  confirm();
  select('清理任务记录');
  expect(confirmation()).toHaveValue('');
  expect(days()).toHaveValue('365');
  vi.mocked(apiFetch).mockResolvedValueOnce(Response.json(legacy));
  fireEvent.click(inspect());
  await screen.findByText(/预览与所选范围或保留天数不一致/);
  expect(screen.queryByText('预览：monitoring_snapshots')).toBeNull();
  expect(submit()).toBeDisabled();
  expect(writes()).toHaveLength(0);
});

it('两类手动保留天数独立，改动清空确认，提交完整复验清理预览', async () => {
  select('清理任务记录');
  enterDays('30');
  vi.mocked(apiFetch).mockResolvedValueOnce(Response.json(preview('cleanup_runs', 30)));
  fireEvent.click(inspect());
  await screen.findByText('预览：cleanup_runs');
  expect(apiFetch).toHaveBeenLastCalledWith(`${base}/preview?scope=cleanup_runs&retention_days=30`, expect.anything());
  confirm();
  expect(submit()).toBeEnabled();
  enterDays('90');
  expect(submit()).toBeDisabled();
  expect(confirmation()).toHaveValue('');
  select('备份复验记录');
  expect(days()).toHaveValue('365');
  enterDays('3650');
  select('清理任务记录');
  expect(days()).toHaveValue('90');
  select('备份复验记录');
  const result = preview('verification_runs', 3650);
  vi.mocked(apiFetch).mockResolvedValueOnce(Response.json(result));
  fireEvent.click(inspect());
  await screen.findByText('预览：verification_runs');
  expect(apiFetch).toHaveBeenLastCalledWith(`${base}/preview?scope=verification_runs&retention_days=3650`, expect.anything());
  confirm();
  vi.mocked(apiFetch).mockResolvedValueOnce(Response.json({ id: 'task', kind: 'cleanup', status: 'queued', result: {} }));
  fireEvent.click(submit());
  await screen.findByText('历史清理已提交后台执行');
  expect(writes()).toHaveLength(1);
  expect(JSON.parse(String(writes()[0][1]?.body))).toEqual({ kind: 'cleanup', confirmation: 'delete', preview: result });
});

it('空白、小数和超限天数禁用统计，切换类别后晚到的统计不能覆盖当前确认', async () => {
  select('清理任务记录');
  for (const value of ['', '29', '3651', '32.5', '1e2']) {
    enterDays(value);
    expect(inspect()).toBeDisabled();
  }
  expect(apiFetch).toHaveBeenCalledTimes(1);
  enterDays('60');
  let resolve!: (response: Response) => void;
  vi.mocked(apiFetch).mockImplementationOnce(() => new Promise(done => { resolve = done; }));
  fireEvent.click(inspect());
  const signal = vi.mocked(apiFetch).mock.calls.at(-1)?.[1]?.signal;
  select('备份复验记录');
  expect(signal?.aborted).toBe(true);
  vi.mocked(apiFetch).mockResolvedValueOnce(Response.json(preview('verification_runs')));
  fireEvent.click(inspect());
  await screen.findByText('预览：verification_runs');
  confirm();
  await act(async () => resolve(Response.json(preview('cleanup_runs', 60))));
  expect(screen.queryByText('预览：cleanup_runs')).toBeNull();
  expect(submit()).toBeEnabled();
  expect(writes()).toHaveLength(0);
});

it('拒绝与所选天数、资源或数量不符的清理预览', async () => {
  select('清理任务记录');
  for (const response of [
    preview('cleanup_runs', 180),
    { ...preview('cleanup_runs'), counts: preview('monitoring_snapshots').counts },
    { ...preview('cleanup_runs'), total: 2 },
  ]) {
    vi.mocked(apiFetch).mockResolvedValueOnce(Response.json(response));
    fireEvent.click(inspect());
    await screen.findByText(/预览与所选范围或保留天数不一致/);
    await waitFor(() => expect(inspect()).toBeEnabled());
    expect(submit()).toBeDisabled();
    expect(confirmation()).toBeDisabled();
  }
  expect(writes()).toHaveLength(0);
});
