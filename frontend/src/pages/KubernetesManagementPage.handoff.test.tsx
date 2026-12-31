import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { KubernetesManagementPage } from './KubernetesManagementPage';
import { KubernetesOperationsPage } from './KubernetesOperationsPage';

const first = { id: 'first', name: '甲集群', lifecycle: 'active', revision: 1 };
const second = { id: 'second', name: '乙集群', lifecycle: 'active', revision: 8 };
const profile = { id: 'scale', action: 'scale', label: '扩容方案', available: true, reason: '', summary: '新增节点' };
const helm = {
  ...profile, id: 'upgrade-helm', action: 'helm', label: '发布升级',
  summary: `升级 payments/app，UID target，修订 7，sha256:${'a'.repeat(64)} → sha256:${'b'.repeat(64)}`,
};
const admin = { role: 'admin' } as const;
const writes: string[] = [];
const reads: string[] = [];
let plans = [profile, helm];
let clusters = [first, second];
let pending: ((url: string) => Promise<Response> | undefined);

beforeEach(() => {
  reads.length = writes.length = 0;
  plans = [profile, helm];
  clusters = [first, second];
  pending = () => undefined;
  vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
    if ((init?.method ?? 'GET') !== 'GET') {
      writes.push(url);
      return Response.json({}, { status: 409 });
    }
    reads.push(url);
    const delayed = pending(url);
    if (delayed) return delayed;
    if (url.includes('clusters?')) return Response.json({ items: clusters, total: clusters.length });
    if (url.endsWith('/profiles')) return Response.json({ items: plans });
    if (url.endsWith('/helm-charts')) return Response.json({ enabled: false, charts: [] });
    if (url.endsWith('/change-capabilities')) {
      const item = clusters.find(cluster => url.includes(`/${cluster.id}/`));
      return Response.json({ cluster_id: item?.id, cluster_revision: item?.revision, actions: [] });
    }
    return Response.json({ items: [], total: 0 });
  });
});
afterEach(() => { vi.unstubAllGlobals(); expect(writes).toEqual([]); });

const tab = (name: string) => fireEvent.click(screen.getByRole('tab', { name }));
const button = (name: string) => screen.getByRole('button', { name });
async function choose(name: string, option: string) {
  const input = await screen.findByRole('combobox', { name });
  await waitFor(() => expect(input).toBeEnabled());
  fireEvent.mouseDown(input);
  fireEvent.click((await screen.findAllByText(option)).at(-1)!);
}

describe('预检与工单衔接', () => {
  it('优先使用显式集群和动作，双向返回不套用其他集群或默认方案', async () => {
    render(<KubernetesManagementPage currentUser={admin} />);
    tab('变更工单');
    await choose('目标集群', '甲集群');
    await screen.findByText('暂无变更记录');
    tab('变更预检');
    await choose('目标集群', '乙集群');
    await choose('变更类型', 'Helm 预检');
    expect(screen.getByText(/已核验的历史版本.*目标修订.*来源摘要/)).toBeVisible();
    reads.length = 0;
    fireEvent.click(button('前往变更工单'));
    await screen.findByText('暂无变更记录');
    expect(screen.getByText('乙集群', { selector: '.ant-select-selection-item' })).toBeVisible();
    expect(screen.queryByText('提交申请')).toBeNull();
    expect(reads.some(url => url.includes('/second/operations/profiles'))).toBe(true);
    expect(reads.some(url => url.includes('/first/operations'))).toBe(false);
    await choose('变更方案', '发布升级');
    expect(screen.getByText(helm.summary)).toBeVisible();
    expect(screen.queryByText('扩容方案')).toBeNull();
    expect(button('提交申请')).toBeDisabled();
    fireEvent.click(button('前往变更预检'));
    await screen.findByRole('combobox', { name: '受信 Chart' });
    expect(screen.getByText('乙集群', { selector: '.ant-select-selection-item' })).toBeVisible();
    expect(screen.queryByLabelText('新增节点数')).toBeNull();
  });

  it.each([['备份预检', '生成备份'], ['恢复预检', '执行恢复']])(
    '%s 不暗示工单能力未交付，无匹配方案时不得代选其他操作',
    async (action, label) => {
      render(<KubernetesManagementPage currentUser={admin} />);
      tab('变更预检');
      await choose('目标集群', '乙集群');
      await choose('变更类型', action);
      expect(screen.getByText(new RegExp(`${label}.*变更工单`))).toBeVisible();
      expect(screen.queryByText(/暂未开放/)).toBeNull();
      fireEvent.click(button('前往变更工单'));
      expect(await screen.findByText(/没有匹配的变更方案/)).toBeVisible();
      expect(screen.queryByRole('combobox', { name: '变更方案' })).toBeNull();
      expect(screen.getByText('暂无变更记录')).toBeVisible();
    },
  );

  it('集群修订变化后不沿用旧目标，重新选择才加载方案', async () => {
    clusters = [{ ...first, revision: first.revision + 1 }, second];
    render(<KubernetesOperationsPage initialCluster={first} onPreflight={vi.fn()} />);
    await screen.findByText(/集群修订已变化/);
    expect(reads.some(url => url.includes('/operations'))).toBe(false);
    await choose('目标集群', '甲集群');
    expect(await screen.findByText('暂无变更记录')).toBeVisible();
    expect(reads.some(url => url.includes('/first/operations'))).toBe(true);
  });

  it('集群消失时不选同名或第一条记录', async () => {
    clusters = [{ ...second, name: first.name }];
    render(<KubernetesOperationsPage initialCluster={first} onPreflight={vi.fn()} />);
    expect(await screen.findByText(/目标集群不在当前可用列表/)).toBeVisible();
    expect(reads.some(url => url.includes('/operations'))).toBe(false);
    expect(screen.queryByRole('button', { name: '前往变更预检' })).toBeNull();
  });

  it('预检第二页选中的集群传递给工单，目标页加载不读取第一页', async () => {
    pending = url => url.includes('/clusters?') ? Promise.resolve(Response.json({
      items: url.includes('offset=50') ? [second] : [first], total: 51,
    })) : undefined;
    const view = render(<KubernetesManagementPage currentUser={admin} />);
    tab('变更预检');
    await waitFor(() => expect(view.container.querySelector('.ant-pagination-next')).toBeInTheDocument());
    fireEvent.click(view.container.querySelector('.ant-pagination-next')!);
    await choose('目标集群', '乙集群');
    await waitFor(() => expect(button('前往变更工单')).toBeEnabled());
    reads.length = 0;
    fireEvent.click(button('前往变更工单'));
    await screen.findByText('暂无变更记录');
    expect(screen.getByText('乙集群', { selector: '.ant-select-selection-item' })).toBeVisible();
    expect(reads.some(url => url.includes('/clusters?offset=0'))).toBe(false);
    expect(reads.some(url => url.includes('/second/operations/profiles'))).toBe(true);
    expect(reads.some(url => url.includes('/first/operations'))).toBe(false);
  });

  it('从已缓存集群进入工单后，最新修订变化会清除旧申请', async () => {
    let resolve!: (value: Response) => void;
    render(<KubernetesManagementPage currentUser={admin} />);
    tab('变更预检');
    await choose('目标集群', '乙集群');
    pending = url => url.includes('/clusters?') ? new Promise<Response>(finish => { resolve = finish; }) : undefined;
    fireEvent.click(button('前往变更工单'));
    await choose('变更方案', '扩容方案');
    fireEvent.change(await screen.findByLabelText('申请原因'), { target: { value: '不能向旧目标提交' } });
    expect(button('提交申请')).toBeDisabled();
    await act(async () => resolve(Response.json({ items: [{ ...second, revision: 9 }], total: 1 })));
    expect(await screen.findByText(/集群修订已变化/)).toBeVisible();
    expect(screen.queryByRole('button', { name: '提交申请' })).toBeNull();
    expect(screen.queryByDisplayValue('不能向旧目标提交')).toBeNull();
  });

  it('Helm 工单的二次确认保留完整范围及修订，取消不写入', async () => {
    const now = new Date().toISOString();
    pending = url => url.includes('/first/operations?') ? Promise.resolve(Response.json({
      items: [{
        ...helm, id: 'ticket-1', cluster_revision: 1, profile_id: helm.id, status: 'approved',
        requested_by: 'qa-a', reviewed_by: 'qa-b', created_at: now, updated_at: now, expires_at: now,
        trace_id: 'trace-qa', can_execute: true, can_review: false, can_reconcile: false,
      }], total: 1,
    })) : undefined;
    render(<KubernetesOperationsPage initialCluster={first} onPreflight={vi.fn()} />);
    fireEvent.click(await screen.findByLabelText('查看工单：ticket-1'));
    expect(screen.getByText(helm.summary)).toBeVisible();
    fireEvent.click(button('执行变更'));
    const dialog = await screen.findByRole('dialog');
    await waitFor(() => expect(within(dialog).getByText(/目标集群：甲集群（修订 1）/)).toBeVisible());
    expect(within(dialog).getByText(`${helm.label} · ${helm.summary}`)).toBeVisible();
    fireEvent.click(within(dialog).getByRole('button', { name: /返\s*回/ }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  });

  it('旧集群的能力迟到时不覆盖当前集群，刷新失败保留内容且暂停操作', async () => {
    let resolve!: (value: Response) => void;
    pending = url => url.endsWith('/first/change-capabilities')
      ? new Promise<Response>(finish => { resolve = finish; }) : undefined;
    render(<KubernetesManagementPage currentUser={admin} />);
    tab('变更预检');
    await choose('目标集群', '甲集群');
    await waitFor(() => expect(resolve).toBeTypeOf('function'));
    await choose('目标集群', '乙集群');
    await screen.findByRole('region', { name: '变更能力' });
    await act(async () => resolve(Response.json({
      cluster_id: first.id, cluster_revision: 1, actions: [{ action: 'scale', reason: '过期的甲集群能力' }],
    })));
    expect(screen.queryByText('过期的甲集群能力')).toBeNull();
    pending = url => url.includes('clusters?') ? Promise.resolve(Response.json({}, { status: 503 })) : undefined;
    fireEvent.click(button('刷新集群'));
    await screen.findByText(/目标集群刷新失败/);
    expect(screen.getByText('乙集群', { selector: '.ant-select-selection-item' })).toBeVisible();
    expect(button('前往变更工单')).toBeDisabled();
    const notice = screen.getByText(/目标集群刷新失败/).closest('.ant-alert')!;
    pending = () => undefined;
    fireEvent.click(within(notice as HTMLElement).getByRole('button', { name: /重\s*试/ }));
    await waitFor(() => expect(button('前往变更工单')).toBeEnabled());
  });
});
