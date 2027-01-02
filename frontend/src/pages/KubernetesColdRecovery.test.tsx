import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { resetResources } from '../hooks/resourceStore';
import { KubernetesBackupRegistry } from './KubernetesBackupRegistry';
import { KubernetesChangesPage } from './KubernetesChangesPage';

const cluster = { id: 'lab', revision: 3, name: '业务集群', lifecycle: 'active' };
const backup = {
  id: 'order', cluster_id: cluster.id, cluster_revision: 3, name: 'order-archive', namespaces: ['orders'],
  storage_key: 'archive/2026', status: 'registered', verified_at: null,
};
const report = {
  bundle_id: 'cold-2026', cluster_revision: 3, node_count: 4, control_plane_count: 1, etcd_count: 1,
  disk_count: 5, volume_count: 0, byte_size: 5368709120, archived_at: '2026-12-30T00:00:00Z',
  restored_at: '2026-12-30T01:00:00Z', inventory_sha256: 'd'.repeat(64),
};
const coldUrl = '/api/v1/kubernetes/clusters/lab/backups/cold-recovery?expected_revision=3';
const cold = vi.fn<() => Promise<Response>>();
const list = vi.fn<() => Promise<Response>>();
const targets = vi.fn<() => Promise<Response>>();
const verify = vi.fn<() => Promise<Response>>();
const http = vi.fn(async (url: string) => {
  if (url.endsWith('/verify')) return verify();
  if (url.includes('/cold-recovery?')) return cold();
  if (url.includes('/backups?')) return list();
  if (url.endsWith('/change-capabilities')) {
    return Response.json({ actions: [], cluster_id: cluster.id, cluster_revision: 3 });
  }
  if (url.includes('/clusters?')) return targets();
  throw new Error('意外请求');
});
const registry = (revision = 3) => <KubernetesBackupRegistry clusterId="lab" revision={revision} mode="backup" />;
const panel = () => within(screen.getByRole('region', { name: '整集群冷备' }));
const refresh = () => fireEvent.click(panel().getByRole('button', { name: '刷新整集群冷备' }));
function openDraft() {
  fireEvent.click(screen.getByRole('button', { name: '登记已有备份' }));
  const input = screen.getByRole('textbox', { name: '备份名称' });
  fireEvent.change(input, { target: { value: 'in-progress' } });
  return input;
}

const keys = ['target', 'backup', 'restore', 'volumes', 'workloads', 'read_write', 'handover'];
const evidence = (confirmed: number) => ({
  status: confirmed === 7 ? 'verified' : 'partial',
  steps: keys.map((key, index) => ({
    key, label: `步骤 ${index + 1}`, detail: `核对说明 ${index + 1}`,
    status: index < confirmed ? 'verified' : 'pending',
    checked_at: index < confirmed ? '2026-12-31T02:30:00Z' : null,
  })),
});
const withEvidence = (continuity: unknown) =>
  Response.json({ status: 'restored', report, reason: '', continuity });

describe('整集群冷备与登记记录', { timeout: 25_000 }, () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.stubGlobal('fetch', http);
    cold.mockImplementation(async () => Response.json({ status: 'restored', report, reason: '' }));
    list.mockImplementation(async () => Response.json({ items: [backup], total: 1 }));
    targets.mockImplementation(async () => Response.json({ items: [cluster], total: 1 }));
  });
  afterEach(() => vi.unstubAllGlobals());

  it('受控执行入口区分只读预检与实际切换，不在管理站提交运维凭据', async () => {
    render(registry());
    await panel().findByText(report.bundle_id);
    fireEvent.click(panel().getByText('整集群一键恢复与在线多卷迁移'));
    const entry = within(panel().getByRole('region', { name: 'Linux 受控执行' }));
    expect(entry.getByText(/libvirt/)).toBeVisible();
    expect(entry.getByText(/停写/)).toBeVisible();
    expect(entry.getByText(/自动接管/)).toHaveTextContent('写入栅栏');
    expect(entry.getByText(/不停机迁移/)).toHaveTextContent('协作式对象卷');
    expect(entry.getByText('增量复制与回切')).toBeVisible();
    expect(entry.getByText('在线磁盘迁移')).toBeVisible();
    expect(entry.getByText(/continuity_run.py check/)).toBeVisible();
    expect(entry.getByText(/continuity_run.py run/)).toHaveTextContent('--confirm "$BATCH_ID"');
    fireEvent.click(entry.getByText('增量复制与回切'));
    expect(entry.getByText(/continuity_run.py run/)).toHaveTextContent('--expect-mode cycle');
    fireEvent.click(entry.getByText('在线磁盘迁移'));
    expect(entry.getByText(/continuity_run.py check/)).toHaveTextContent('--expect-mode mirror');
    expect(entry.getByText(/continuity_run.py run/)).toHaveTextContent('--expect-mode mirror');
    expect(entry.queryByRole('textbox')).toBeNull();
    expect(http).toHaveBeenCalledTimes(2);
  });

  it('重建与迁移证据各自计数，未核验的步骤不补时间', async () => {
    cold.mockResolvedValueOnce(withEvidence({ status: 'partial', rebuild: evidence(7), migration: evidence(2) }));
    render(registry());
    const rebuild = within(await panel().findByRole('region', { name: '集群重建' }));
    const migration = within(panel().getByRole('region', { name: '集群迁移' }));
    expect(rebuild.getByText('7 / 7 项已核验')).toBeVisible();
    expect(migration.getByText('2 / 7 项已核验')).toBeVisible();
    expect(migration.getAllByText('待核验')).toHaveLength(5);
    expect(migration.getByText('核对说明 7')).toBeVisible();
    expect(migration.getAllByRole('time')).toHaveLength(2);
    expect(cold).toHaveBeenCalledTimes(1);
  });

  it('未配置和回执错误相互独立，后续刷新不会继续展示旧证据', async () => {
    cold.mockResolvedValueOnce(withEvidence({ status: 'verified', rebuild: evidence(7), migration: evidence(7) }));
    render(registry());
    await panel().findByText('重建与迁移回执均已核验');
    expect(panel().queryByText(/业务.*待验收/)).toBeNull();
    cold.mockResolvedValueOnce(Response.json({
      status: 'unconfigured', reason: '未登记冷备清册', report: null,
      continuity: { status: 'error', rebuild: { status: 'not_configured', steps: [] },
        migration: { status: 'error', reason: '迁移回执与修订不符', steps: [] } },
    }));
    refresh();
    expect(await panel().findByText('迁移回执与修订不符')).toBeVisible();
    expect(within(panel().getByRole('region', { name: '集群重建' })).getByText('未配置')).toBeVisible();
    expect(panel().queryByText('7 / 7 项已核验')).toBeNull();
  });

  it.each(['missing', 'duplicate', 'time', 'status'])('拒绝不完整或自相矛盾的通过回执：%s', async problem => {
    const rebuild = evidence(7);
    if (problem === 'missing') rebuild.steps.pop();
    if (problem === 'duplicate') rebuild.steps[1].key = 'target';
    if (problem === 'time') rebuild.steps[1].checked_at = 'invalid';
    if (problem === 'status') rebuild.steps[1].status = 'pending';
    cold.mockResolvedValueOnce(withEvidence({ status: 'verified', rebuild, migration: evidence(7) }));
    render(registry());
    expect(await panel().findByText(/回执信息不完整/)).toBeVisible();
    expect(panel().queryByText('重建与迁移回执均已核验')).toBeNull();
    expect(panel().getByText(report.bundle_id)).toBeVisible();
  });

  it('按集群和修订查询，仅确认隔离介质还原，不声称实际业务恢复', async () => {
    render(registry());
    expect(await panel().findByText('隔离还原校验通过')).toBeVisible();
    expect(http).toHaveBeenCalledWith(coldUrl, expect.objectContaining({ signal: expect.any(AbortSignal) }));
    expect(panel().getByText(/集群启动.*业务.*待验收/)).toBeVisible();
    expect(panel().getByText('cold-2026')).toBeVisible();
    expect(panel().getByText('5 GiB')).toBeVisible();
    expect(panel().getByText('0')).toBeVisible();
    expect(panel().getByText(report.inventory_sha256)).toBeInTheDocument();
  });

  it('慢请求与未配置均不填入默认数字，不阻塞原有登记', async () => {
    let finish!: (response: Response) => void;
    cold.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    render(registry());
    expect(await screen.findByText(backup.name)).toBeVisible();
    const input = openDraft();
    expect(panel().queryByText('0')).toBeNull();
    await act(async () => finish(Response.json({ status: 'unconfigured', reason: '未登记离线清册', report: null })));
    expect(panel().getByText('未登记离线清册')).toBeVisible();
    expect(panel().queryByText('0')).toBeNull();
    expect(input).toHaveValue('in-progress');
  });

  it('重进立即显示同修订结果，冷备超时仅局部重试，登记保持可用', async () => {
    const { unmount } = render(registry());
    await screen.findByText(backup.name);
    await panel().findByText(report.bundle_id);
    unmount();
    render(registry());
    expect(panel().getByText(report.bundle_id)).toBeVisible();
    expect(screen.getByText(backup.name)).toBeVisible();
    const input = openDraft();
    cold.mockRejectedValueOnce(new DOMException('timeout', 'TimeoutError'));
    refresh();
    expect(await panel().findByText(/上次成功读取/)).toBeVisible();
    expect(panel().getByText(report.bundle_id)).toBeVisible();
    cold.mockImplementationOnce(async () => Response.json({
      status: 'archived', reason: '', report: { ...report, restored_at: null },
    }));
    fireEvent.click(panel().getByRole('button', { name: /重\s*试/ }));
    expect(await panel().findByText('已归档')).toBeVisible();
    expect(panel().queryByText('隔离还原校验通过')).toBeNull();
    expect(input).toHaveValue('in-progress');
    expect(list).toHaveBeenCalledTimes(1);
  });

  it('切换修订后不保留上次回执，迟到响应也不回填', async () => {
    let finish!: (response: Response) => void;
    cold.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    const { rerender } = render(registry());
    await screen.findByText(backup.name);
    cold.mockImplementationOnce(async () => Response.json({ status: 'invalid', reason: '清册不匹配', report: null }));
    rerender(registry(4));
    expect(await panel().findByText('清册不匹配')).toBeVisible();
    await act(async () => finish(Response.json({ status: 'restored', report, reason: '' })));
    expect(panel().queryByText(report.bundle_id)).toBeNull();
    expect(panel().queryByText('隔离还原校验通过')).toBeNull();
  });

  it('服务端明确修订冲突时不再展示旧回执', async () => {
    render(registry());
    await panel().findByText(report.bundle_id);
    openDraft();
    cold.mockImplementationOnce(async () => Response.json({}, { status: 409 }));
    refresh();
    await panel().findByText(/集群配置已变化/);
    expect(panel().queryByText(report.bundle_id)).toBeNull();
    expect(screen.queryByDisplayValue('in-progress')).toBeNull();
    cold.mockRejectedValueOnce(new DOMException('timeout', 'TimeoutError'));
    refresh();
    await panel().findByText(/读取超时/);
    expect(panel().queryByText(report.bundle_id)).toBeNull();
    expect(screen.queryByDisplayValue('in-progress')).toBeNull();
  });

  it('文件校验成功就更新原行，后台复核期间不清表也不重复提交', async () => {
    render(registry());
    await screen.findByText(backup.name);
    let release!: (response: Response) => void;
    list.mockReturnValueOnce(new Promise(resolve => { release = resolve; }));
    const verified = { ...backup, status: 'verified', verified_at: '2026-12-30T01:00:00Z' };
    verify.mockImplementationOnce(async () => Response.json(verified));
    const button = screen.getByText('校验文件');
    fireEvent.click(button);
    fireEvent.click(button);
    expect(await screen.findByText('文件校验通过')).toBeVisible();
    expect(screen.getByText(backup.name)).toBeVisible();
    expect(verify).toHaveBeenCalledTimes(1);
    await act(async () => release(Response.json({ items: [verified], total: 1 })));
    expect(screen.getByText('文件校验通过')).toBeVisible();
  });

  it('撤权后所有备份数据及编辑草稿同时清除', async () => {
    render(registry());
    await panel().findByText(report.bundle_id);
    await screen.findByText(backup.name);
    openDraft();
    cold.mockImplementationOnce(async () => Response.json({}, { status: 403 }));
    refresh();
    await waitFor(() => expect(screen.queryByText(backup.name)).toBeNull());
    expect(screen.queryByDisplayValue('in-progress')).toBeNull();
    expect(screen.queryByText(report.bundle_id)).toBeNull();
    expect(screen.queryByRole('button', { name: '登记已有备份' })).toBeNull();
  });

  it('刷新集群期间和临时失败后均保留原登记表单，失效身份不保留', async () => {
    render(<KubernetesChangesPage initialCluster={cluster} initialAction="backup" />);
    await screen.findByText(backup.name);
    openDraft();
    targets.mockImplementationOnce(async () => Response.json({}, { status: 503 }));
    fireEvent.click(screen.getByRole('button', { name: '刷新集群' }));
    expect(screen.getByDisplayValue('in-progress')).toBeVisible();
    await screen.findByText(/目标集群刷新失败/);
    expect(screen.getByDisplayValue('in-progress')).toBeVisible();
    expect(screen.getByText(backup.name)).toBeVisible();
    act(() => resetResources());
    expect(screen.queryByDisplayValue('in-progress')).toBeNull();
    expect(screen.queryByText(backup.name)).toBeNull();
  });
});
