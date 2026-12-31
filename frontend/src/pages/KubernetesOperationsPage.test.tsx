import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { KubernetesOperationsPage } from './KubernetesOperationsPage';

const cluster = { id: 'unit-a', revision: 5, lifecycle: 'active', name: '甲集群' };
const other = { ...cluster, id: 'unit-b', name: '乙集群' };
const root = `/api/v1/kubernetes/clusters/${cluster.id}/operations`;
const profile = { id: 'plan-1', label: '应用备份', action: 'backup', summary: '财务应用的备份', available: true, reason: '' };
const adopt = { ...profile, id: 'read-plan', action: 'helm_adopt', label: '登记已有应用', summary: '业务区 / 应用甲 · 修订 12' };
const date = new Date().toISOString();
const pending = {
  ...profile, profile_id: profile.id, id: 'order-id', cluster_revision: 5, status: 'pending', reason: '进行每月例行备份',
  requested_by: 'admin-a', reviewed_by: null, review_reason: null, created_at: date, updated_at: date,
  expires_at: new Date(Date.now() + 60 * 60_000).toISOString(), result: null, trace_id: 'audit-id',
  can_review: false, can_execute: false, can_reconcile: false,
};
const adoptRow = { ...pending, action: adopt.action, label: adopt.label, summary: adopt.summary, profile_id: adopt.id };
const approved = { ...adoptRow, status: 'approved', can_execute: true, reviewed_by: 'admin-b' };
const response = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status });
let plans: typeof profile[];
let records: Array<Record<string, unknown>>;
let post: (url: string) => Promise<Response>;
let read: (url: string) => Promise<Response> | undefined;
const writes: { url: string; body: unknown }[] = [];

beforeEach(() => {
  plans = [profile];
  records = [];
  writes.length = 0;
  read = () => undefined;
  post = async () => response(pending);
  vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
    if (init?.method === 'POST') {
      writes.push({ url, body: JSON.parse(String(init.body)) });
      return post(url);
    }
    const custom = read(url);
    if (custom) return custom;
    if (url.startsWith('/api/v1/kubernetes/clusters?')) return response({ items: [cluster, other], total: 2 });
    if (url === `${root}/profiles`) return response({ items: plans });
    if (url.startsWith(`${root}?`)) return response({ items: records, total: records.length });
    return response({ items: [], total: 0 });
  });
});
afterEach(() => { vi.unstubAllGlobals(); });
const show = () => render(<KubernetesOperationsPage initialCluster={cluster} onPreflight={() => undefined} />);
const button = (name: string) => screen.getByRole('button', { name });
const open = async () => fireEvent.click(await screen.findByLabelText('查看工单：order-id'));
const fill = (name: string, value: string) => fireEvent.change(screen.getByLabelText(name), { target: { value } });
async function choose(name: string, option: string) {
  fireEvent.mouseDown(await screen.findByLabelText(name, { selector: 'input[role="combobox"]' }));
  fireEvent.click((await screen.findAllByText(option)).at(-1)!);
}

describe('Helm 历史方案', () => {
  const historical = { ...profile, action: 'helm', id: 'approved-3', label: '订单应用回退',
    summary: `回退至指定已核验版本。目标来源 orders，sha256:${'a'.repeat(64)}。目标工单 order-3。目标修订 3，回退跨度 4 个修订。` };
  const prior = { ...historical, id: 'approved-6', summary: '目标工单 order-6。目标修订 6，回退跨度 1 个修订。' };
  beforeEach(() => { plans = [historical, prior]; });

  it('同名方案按实际目标摘要区分，申请只引用选择的受信方案', async () => {
    show();
    fireEvent.mouseDown(await screen.findByRole('combobox', { name: '变更方案' }));
    await waitFor(() => expect(screen.getByText(prior.summary)).toBeVisible());
    fireEvent.click(screen.getByText(historical.summary));
    const area = within(screen.getByRole('region', { name: '可用变更方案' }));
    expect(area.getByText(historical.summary)).toBeVisible();
    expect(area.getAllByRole('textbox')).toHaveLength(1);
    fill('申请原因', '选择已核验的稳定版本');
    fireEvent.click(button('提交申请'));
    await screen.findByText(/申请已登记/);
    expect(writes).toEqual([{ url: root, body: {
      profile_id: historical.id, reason: '选择已核验的稳定版本', expected_revision: 5, request_id: expect.any(String),
    } }]);
  });

  it('刷新后同编号的目标变化时清除选择，不能带旧原因申请新目标', async () => {
    plans = [historical];
    show();
    await choose('变更方案', historical.label);
    fill('申请原因', '仅允许回退到第三版');
    plans = [{ ...historical, summary: prior.summary }];
    fireEvent.click(button('刷新集群与方案'));
    await waitFor(() => expect(screen.queryByLabelText('申请原因')).toBeNull());
    expect(screen.queryByText('提交申请')).toBeNull();
    expect(writes).toHaveLength(0);
  });

  it('历史不完整时仍可查看目标与原因，不能申请', async () => {
    plans = [{ ...historical, available: false, reason: '历史修订链不完整' }];
    show();
    await choose('变更方案', historical.label);
    expect(screen.getByText('历史修订链不完整')).toBeVisible();
    expect(screen.queryByText('提交申请')).toBeNull();
  });

  it('工单和确认弹窗均展示审批时完整目标与摘要', async () => {
    records = [{ ...approved, action: 'helm', label: historical.label, summary: historical.summary, profile_id: historical.id }];
    show();
    await open();
    expect(screen.getByText(historical.summary)).toBeVisible();
    fireEvent.click(button('执行变更'));
    const modal = await screen.findByRole('dialog');
    await waitFor(() => expect(within(modal).getByText(/目标修订 3，回退跨度 4 个修订/)).toBeVisible());
    expect(writes).toHaveLength(0);
  });
});

describe('集群变更工单', () => {
  it('缺少现场配置时保留预检和记录，不展示提交按钮', async () => {
    plans = [];
    records = [pending];
    show();
    expect(await screen.findByText(/尚未配置变更方案/)).toBeVisible();
    expect(button('前往变更预检')).toBeVisible();
    await open();
    expect(screen.getByText('audit-id')).toBeVisible();
    expect(screen.queryByRole('button', { name: '提交申请' })).toBeNull();
    expect(screen.queryByRole('button', { name: '批准申请' })).toBeNull();
    expect(writes).toHaveLength(0);
  });

  it('五类变更使用受信方案，申请绑定修订、原因和一次性请求编号', async () => {
    plans = [profile, ...['scale', 'upgrade', 'restore', 'helm'].map(action => ({ ...profile, id: action, action, label: action }))];
    post = async () => { records = [pending]; return response(pending); };
    show();
    await choose('变更方案', '应用备份');
    expect(screen.getByText(profile.summary)).toBeVisible();
    fill('申请原因', '短');
    const submit = screen.getByText('提交申请').closest('button')!;
    expect(submit).toBeDisabled();
    fill('申请原因', ` ${pending.reason} `);
    expect(submit).toBeEnabled();
    fireEvent.click(submit);
    fireEvent.click(submit);
    await screen.findByLabelText('查看工单：order-id');
    expect(writes).toEqual([{ url: root, body: { profile_id: profile.id, reason: pending.reason, expected_revision: 5,
      request_id: expect.stringMatching(/^[0-9a-f-]{36}$/) } }]);
  });

  it('不可用的方案展示服务端提示，不允许提交', async () => {
    plans = [{ ...profile, available: false, reason: '缺少备份存储' }];
    show();
    await choose('变更方案', '应用备份');
    expect(screen.getByText('缺少备份存储')).toBeVisible();
    expect(screen.queryByText('提交申请')).toBeNull();
  });

  it('申请超时后保留草稿，相同内容手动重试复用原编号', async () => {
    post = async () => { throw new DOMException('timeout', 'TimeoutError'); };
    show();
    await choose('变更方案', '应用备份');
    fill('申请原因', pending.reason);
    fireEvent.click(screen.getByText('提交申请'));
    expect(await screen.findByText(/提交结果尚未确认/)).toBeVisible();
    expect(writes).toHaveLength(1);
    expect(screen.getByLabelText('申请原因')).toHaveValue(pending.reason);
    await waitFor(() => expect(screen.getByText('提交申请').closest('button')).toBeEnabled());
    post = async () => response(pending);
    fireEvent.click(screen.getByText('提交申请'));
    expect(await screen.findByText(/申请已登记/)).toBeVisible();
    expect(writes).toHaveLength(2);
    expect(writes[1]).toEqual(writes[0]);
  });

  it.each([['批准申请', 'approve', 'approved'], ['拒绝申请', 'reject', 'rejected']])(
    '审核在服务端授权后才可进行，%s不会执行操作', async (name, decision, status) => {
      records = [{ ...pending, can_review: true }];
      post = async () => { records = [{ ...pending, status }]; return response(records[0]); };
      show();
      await open();
      fill('审核意见', '已复核命名空间');
      fireEvent.click(button(name));
      expect(await screen.findByText(status === 'approved' ? '已批准 · 未执行' : '已拒绝')).toBeVisible();
      expect(writes).toEqual([{ url: `${root}/order-id/review`, body: { decision, reason: '已复核命名空间' } }]);
    },
  );

  it('执行须二次确认，返回未知时不自动重放', async () => {
    records = [{ ...pending, status: 'approved', can_execute: true }];
    post = async () => {
      records = [{ ...pending, status: 'unknown', can_reconcile: true }];
      return response(records[0]);
    };
    show();
    await open();
    fireEvent.click(screen.getByText('执行变更'));
    expect(writes).toHaveLength(0);
    fireEvent.click(screen.getByText('确认执行'));
    expect(await screen.findByText('结果待核对')).toBeVisible();
    expect(writes).toEqual([{ url: `${root}/order-id/execute`, body: {} }]);
  });

  it('核对未知结果只请求状态，不二次执行', async () => {
    records = [{ ...pending, status: 'unknown', can_reconcile: true }];
    post = async () => {
      records = [{ ...pending, status: 'succeeded', result: '已完成备份' }];
      return response(records[0]);
    };
    show();
    await open();
    fireEvent.click(button('核对状态'));
    expect(await screen.findByText('已完成备份')).toBeVisible();
    expect(writes).toEqual([{ url: `${root}/order-id/reconcile`, body: {} }]);
  });

  it('迟到的旧集群方案不显示到新集群', async () => {
    let release!: (r: Response) => void;
    read = url => url === `${root}/profiles` ? new Promise(resolve => { release = resolve; }) : undefined;
    records = [pending];
    show();
    await open();
    await choose('目标集群', '乙集群');
    expect(await screen.findByText(/尚未配置变更方案/)).toBeVisible();
    await act(async () => release(response({ items: [profile] })));
    expect(screen.queryByText('audit-id')).toBeNull();
    expect(screen.queryByRole('combobox', { name: '变更方案' })).toBeNull();
  });

  it('刷新失败保留原记录并可重试，撤权后清空', async () => {
    records = [pending];
    show();
    await open();
    read = url => url.startsWith(`${root}?`) ? Promise.resolve(response({}, 503)) : undefined;
    fireEvent.click(button('刷新工单'));
    expect(await screen.findByText(/变更记录刷新失败/)).toBeVisible();
    expect(screen.getByText('audit-id')).toBeVisible();
    read = url => url.startsWith(`${root}?`) ? Promise.resolve(response({}, 403)) : undefined;
    fireEvent.click(screen.getByRole('button', { name: /重\s*试/ }));
    await waitFor(() => expect(screen.queryByText('audit-id')).toBeNull());
  });
});

describe('已有 Helm 发布只读纳管', () => {
  beforeEach(() => { plans = [adopt]; });

  it('从 Helm 预检进入不自动选中，手动选择后仍可返回同一 Helm 预检', async () => {
    plans.push(profile, { ...profile, id: 'new', action: 'helm', label: '安装应用' });
    const back = vi.fn();
    render(<KubernetesOperationsPage initialCluster={cluster} initialAction="helm" onPreflight={back} />);
    await screen.findByText('暂无变更记录');
    expect(screen.queryByText('提交申请')).toBeNull();
    await choose('变更方案', adopt.label);
    expect(screen.getByText(adopt.summary)).toBeVisible();
    expect(screen.getByText(/不修改集群资源/)).toBeVisible();
    expect(screen.queryByText(profile.label)).toBeNull();
    fireEvent.click(button('前往变更预检'));
    expect(back).toHaveBeenCalledWith(cluster, 'helm');
    expect(writes).toHaveLength(0);
  });

  it('纳管只提交受信方案标识和当前修订，不提前写入核验结果', async () => {
    post = async () => { records = [adoptRow]; return response(adoptRow); };
    show();
    await choose('方案类型', 'Helm 只读纳管');
    await choose('变更方案', adopt.label);
    fill('申请原因', '核对已有应用归属');
    fireEvent.click(button('提交申请'));
    await screen.findByText('待审批');
    expect(writes).toEqual([{ url: root, body: {
      request_id: expect.any(String), profile_id: adopt.id, expected_revision: cluster.revision, reason: '核对已有应用归属',
    } }]);
    expect(screen.queryByText('已纳管')).toBeNull();
  });

  it('另一位管理员只能审批，批准后不会自动核验', async () => {
    records = [{ ...adoptRow, can_review: true }];
    post = async () => { records = [{ ...approved, can_execute: false }]; return response(records[0]); };
    show();
    await open();
    expect(screen.getByText(/不修改集群资源/)).toBeVisible();
    fill('审核意见', '已确认发布身份和当前修订');
    fireEvent.click(button('批准申请'));
    await screen.findByText('已批准 · 待核验');
    expect(screen.queryByText('只读核验并纳管')).toBeNull();
    expect(writes).toEqual([{ url: `${root}/order-id/review`, body: { decision: 'approve', reason: '已确认发布身份和当前修订' } }]);
  });

  it.each([['succeeded', '已纳管'], ['failed', '核验失败']])('核验明确确认后仅提交一次：%s', async (status, feedback) => {
    records = [approved];
    post = async () => { records = [{ ...adoptRow, status }]; return response(records[0]); };
    show();
    await open();
    expect(screen.queryByText('执行变更')).toBeNull();
    fireEvent.click(button('只读核验并纳管'));
    const dialog = await screen.findByRole('dialog');
    await waitFor(() => expect(within(dialog).getByText(/不修改集群资源/)).toBeVisible());
    expect(within(dialog).getByText(/业务区.*修订 12/)).toBeVisible();
    expect(writes).toHaveLength(0);
    fireEvent.click(within(dialog).getByRole('button', { name: '确认核验并登记' }));
    await screen.findByText(feedback);
    expect(writes).toEqual([{ url: `${root}/order-id/execute`, body: {} }]);
    if (status === 'failed') expect(screen.queryByText('已纳管')).toBeNull();
  });

  it('核验响应超时先读取工单，只允许人工核对原编号，不重放提交', async () => {
    records = [approved];
    post = async () => {
      records = [{ ...adoptRow, status: 'running', can_reconcile: true }];
      throw new DOMException('timed out', 'TimeoutError');
    };
    show();
    await open();
    fireEvent.click(button('只读核验并纳管'));
    fireEvent.click(await screen.findByText('确认核验并登记'));
    await screen.findByText('核验中');
    expect(writes).toEqual([{ url: `${root}/order-id/execute`, body: {} }]);
    post = async () => { records = [{ ...adoptRow, status: 'succeeded' }]; return response(records[0]); };
    fireEvent.click(button('核对状态'));
    await screen.findByText('已纳管');
    expect(writes[1]).toEqual({ url: `${root}/order-id/reconcile`, body: {} });
    expect(writes).toHaveLength(2);
  });

  it.each(['missing', 'unavailable', 'revision', 'revoked', 'scope'])('登记条件丢失时阻断核验：%s', async mode => {
    if (mode === 'missing') plans = [];
    if (mode === 'unavailable') plans = [{ ...adopt, available: false, reason: '目标版本不符' }];
    if (mode === 'scope') plans = [{ ...adopt, summary: '另一命名空间 / 修订 13' }];
    records = [{ ...approved, cluster_revision: mode === 'revision' ? 4 : 5, can_execute: mode !== 'revoked' }];
    show();
    await open();
    expect(screen.getByText(adopt.summary)).toBeVisible();
    expect(screen.queryByText('只读核验并纳管')).toBeNull();
    expect(screen.queryByText('执行变更')).toBeNull();
    expect(writes).toHaveLength(0);
  });

  it('重启遗留工单在目标已变时仍能按原编号核对并显示未纳管原因', async () => {
    plans = [];
    const interrupted = { ...adoptRow, status: 'running', cluster_revision: 4, can_reconcile: true };
    records = [interrupted];
    post = async () => {
      records = [{ ...interrupted, status: 'failed', can_reconcile: false, result: '集群修订已变化，未纳管' }];
      return response(records[0]);
    };
    show();
    await open();
    expect(screen.queryByText('只读核验并纳管')).toBeNull();
    fireEvent.click(button('核对状态'));
    await screen.findByText('核验失败');
    expect(screen.getByText('集群修订已变化，未纳管')).toBeVisible();
    expect(screen.queryByText('已纳管')).toBeNull();
    expect(writes).toEqual([{ url: `${root}/order-id/reconcile`, body: {} }]);
  });
});
