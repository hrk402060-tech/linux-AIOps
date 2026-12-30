import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { KubernetesOperationsPage } from './KubernetesOperationsPage';

const cluster = { id: 'unit-a', revision: 5, lifecycle: 'active', name: '甲集群' };
const other = { ...cluster, id: 'unit-b', name: '乙集群' };
const root = `/api/v1/kubernetes/clusters/${cluster.id}/operations`;
const profile = { id: 'plan-1', label: '应用备份', action: 'backup', summary: '财务应用的备份', available: true, reason: '' };
const date = new Date().toISOString();
const pending = {
  ...profile, profile_id: profile.id, id: 'order-id', cluster_revision: 5, status: 'pending', reason: '进行每月例行备份',
  requested_by: 'admin-a', reviewed_by: null, review_reason: null, created_at: date, updated_at: date,
  expires_at: new Date(Date.now() + 60 * 60_000).toISOString(), result: null, trace_id: 'audit-id',
  can_review: false, can_execute: false, can_reconcile: false,
};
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
