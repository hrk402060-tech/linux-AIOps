import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { ConfigProvider } from 'antd';
import { beforeEach, expect, it, vi } from 'vitest';
import { AutomationWorkflows } from './AutomationWorkflows';
import { WorkflowEditor } from './WorkflowEditor';

vi.setConfig({ testTimeout: 20000 });
const targets = [
  { id: 'a1', host: '192.0.2.1', name: '资产 A', group_name: '原组', revision: 'v1' },
  { id: 'a2', host: '192.0.2.2', name: '资产 B', group_name: '二组', revision: 'v2' },
];
const group = { id: 'move', label: '准备发布', depends_on: [], kind: 'asset_group' as const,
  asset_ids: targets.map(item => item.id), group_name: '目标组' };
const check = { id: 'check', label: '核验发布', kind: 'manual' as const, depends_on: ['move'] };
const steps = [group, check, { id: 'failure', label: '应急复核', kind: 'manual' as const,
  depends_on: ['check'], when: 'failure' as const }];
const record = { id: 'demo', name: '分组流程', version: 2, steps,
  run: { number: 1, status: 'waiting', states: { move: 'ready', check: 'blocked', failure: 'blocked' }, events: [] } };
const result = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status });
const visible = (text: string | RegExp) =>
  waitFor(() => expect(screen.getByText(text)).toBeVisible(), { timeout: 5000 });
function open() {
  render(<ConfigProvider theme={{ token: { motion: false } }}><AutomationWorkflows scope="group-test" /></ConfigProvider>);
  fireEvent.click(screen.getByLabelText('流程编排'));
}

beforeEach(() => {
  vi.stubGlobal('fetch', vi.fn(async (url: RequestInfo | URL) => {
    if (String(url).includes('/assets?')) return result({ items: targets, total: targets.length });
    if (String(url).endsWith('/targets')) return result(targets);
    if (String(url).endsWith('/demo')) return result(record);
    return result({ items: [{ id: record.id, name: record.name, status: 'waiting' }], total: 1 });
  }));
});

it('shows conditional branches and disables saving a batch without a group', async () => {
  const submit = vi.fn();
  render(<WorkflowEditor scope="wf-edit" source={{ ...record, steps }}
    disabled={false} busy={false} submit={submit} close={vi.fn()} />);
  const input = screen.getByLabelText('目标分组');
  fireEvent.change(input, { target: { value: '' } });
  expect(screen.getByLabelText('保存流程')).toBeDisabled();
  fireEvent.change(input, { target: { value: '预备组' } });
  await waitFor(() => expect(screen.getByLabelText('保存流程')).toBeEnabled());
  fireEvent.click(screen.getByLabelText('编辑步骤 3'));
  expect(screen.getByLabelText('前置失败时执行')).toBeChecked();
  fireEvent.click(screen.getByLabelText('保存流程'));
  expect(submit).toHaveBeenCalledWith(expect.objectContaining({ steps: [
    { ...group, group_name: '预备组' }, check, steps[2],
  ] }));
});

it('requires an explicit batch review and pins the displayed asset revisions', async () => {
  open();
  await visible('准备发布');
  expect(vi.mocked(fetch).mock.calls.some(([url]) => String(url).endsWith('/targets'))).toBe(false);
  fireEvent.click(screen.getByLabelText('核对分组变更'));
  await visible(/资产 A · 192\.0\.2\.1/);
  expect(screen.getByText(/二组 → 目标组/)).toBeVisible();
  expect(vi.mocked(fetch).mock.calls.some(([, init]) => init?.method === 'POST')).toBe(false);
  fireEvent.click(screen.getByLabelText('确认批量分组'));
  await waitFor(() => expect(vi.mocked(fetch).mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(1));
  const body = vi.mocked(fetch).mock.calls.find(([, init]) => init?.method === 'POST')?.[1]?.body;
  expect(JSON.parse(String(body))).toEqual({ action: 'apply', step_id: 'move', version: 2, targets });
});

it('blocks changes on stale preview, shows a retry and never replays automatically', async () => {
  const base = vi.mocked(fetch).getMockImplementation()!;
  let stale = true;
  vi.mocked(fetch).mockImplementation((url, init) => stale && String(url).endsWith('/targets')
    ? Promise.resolve(result({ detail: '预览过期' }, 409)) : base(url, init));
  open();
  await visible('准备发布');
  fireEvent.click(screen.getByLabelText('核对分组变更'));
  await visible('预览过期');
  expect(screen.queryByLabelText('确认批量分组')).toBeNull();
  stale = false;
  fireEvent.click(screen.getByLabelText('刷新分组预览'));
  await visible(/资产 B · 192\.0\.2\.2/);
  expect(vi.mocked(fetch).mock.calls.every(([, init]) => init?.method !== 'POST')).toBe(true);
});

it('shows rollback conflict and never offers replay of failed steps', async () => {
  const base = vi.mocked(fetch).getMockImplementation()!;
  vi.mocked(fetch).mockImplementation((url, init) => String(url).endsWith('/demo')
    ? Promise.resolve(result({ ...record, run: { ...record.run, status: 'rollback_conflict',
      states: { move: 'passed', check: 'failed', failure: 'ready' },
      batch: { before: targets, status: 'conflict', after: targets.map(t => ({ ...t, group_name: '目标组' })),
        actor: 'admin', reverted_by: 'admin' } } })) : base(url, init));
  open();
  await visible(/未覆盖任何资产/);
  expect(screen.queryByText('核验通过')).toBeNull();
  expect(screen.queryByText('重试检查')).toBeNull();
});

it('removes the batch preview after revocation and directs handoff without a replay', async () => {
  const base = vi.mocked(fetch).getMockImplementation()!;
  vi.mocked(fetch).mockImplementation((url, init) => init?.method === 'POST'
    ? Promise.resolve(result({ detail: '权限已变更' }, 403)) : base(url, init));
  open();
  await visible('准备发布');
  fireEvent.click(screen.getByLabelText('核对分组变更'));
  await visible(/资产 A · 192\.0\.2\.1/);
  fireEvent.click(screen.getByLabelText('确认批量分组'));
  await visible(/其他管理员核对/);
  expect(screen.queryByText(/资产 A · /)).toBeNull();
  expect(screen.queryByLabelText('确认批量分组')).toBeNull();
  expect(vi.mocked(fetch).mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(1);
});
