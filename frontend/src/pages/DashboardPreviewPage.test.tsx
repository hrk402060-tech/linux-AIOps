import { act, fireEvent, render, screen } from '@testing-library/react';
import { ConfigProvider } from 'antd';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { DashboardPreviewPage } from './DashboardPreviewPage';

const snapshot = {
  assets: { total: 8, online: 7, offline: 0, unknown: 1, disabled: 0 },
  vulnerabilities: { total: 12, critical: 2, high: 3, medium: 4, low: 3, confirmed: 7, manual_confirmation: 2, pending: 12 },
  scans: { total: 3, queued: 1, running: 0, completed: 2, failed: 0, success_rate: 100 },
  knowledge: {
    active_version: '2026.09.03', active_advisory_count: 320, last_sync_status: 'completed',
    last_sync_at: '2026-09-03T08:00:00Z', freshness: '正常', stale: false,
    source_count: 9, healthy_source_count: 9, stale_source_count: 0, failed_source_count: 0, never_synced_source_count: 0,
  },
  recent_scans: [{ id: 'scan-1', name: '生产环境巡检', scan_type: 'comprehensive', status: 'completed', progress: 100, finding_count: 4, created_at: '2026-09-03T08:00:00Z' }],
  affected_assets: [], resource_alerts: { cpu: 1, memory: 0, disk: 1 },
  monitoring_assets: [{
    asset_id: 'asset-1', asset_name: 'edge-01', host: '10.0.0.8', lifecycle_status: 'enabled', connection_status: 'online',
    metrics: { cpu_percent: 91, memory_percent: 72, disk_percent: 88 }, collected_at: '2026-09-03T08:00:00Z',
    stale: false, active_alerts: 2, critical: 2, high: 2, pending_vulnerabilities: 4, recent_scan_at: '2026-09-03T08:00:00Z', cmdb_services: [],
  }],
  resource_trends: [
    { collected_at: '2026-09-03T07:00:00Z', cpu_percent: 48, memory_percent: 60, disk_percent: 80 },
    { collected_at: '2026-09-03T08:00:00Z', cpu_percent: 91, memory_percent: 72, disk_percent: 88 },
  ],
  active_alerts: [{ asset_id: 'asset-1', asset_name: 'edge-01', metric: 'cpu_percent', value: 91, threshold: 85, triggered_at: '2026-09-03T08:00:00Z' }],
  catalog: { businesses: 2, applications: 4, services: 6, apis: 12, linked_assets: 5, unlinked_assets: 3 },
  service_health: {
    summary: { total: 6, healthy: 4, degraded: 1, unavailable: 0, unobserved: 1 },
    services: [{
      business_id: 'business-1', business_name: '支付平台', application_id: 'app-1', application_name: '支付应用',
      service_id: 'service-1', service_name: '支付 API', service_code: 'PAY-API', service_type: 'api', status: 'degraded',
      asset_count: 1, freshness: 'fresh', stale_assets: 0, online_assets: 1, offline_assets: 0, uncollected_assets: 0, disabled_assets: 0,
      active_alerts: 2, pending_vulnerabilities: 4, critical: 2, high: 2,
      resource_peaks: { cpu_percent: 91, memory_percent: 72, disk_percent: 88 }, last_collected_at: '2026-09-03T08:00:00Z', assets: [],
    }],
  },
  operations: { active_alerts: 4, severe_alerts: 1, active_incidents: 2, severe_incidents: 1, running_tasks: 0, failed_tasks: 0, enabled_schedules: 2, active_probes: 4, failing_probes: 1, unobserved_probes: 0, pending_verification: 2 },
  attention_items: [{ id: 'alert-1', kind: 'alert', title: '数据库连接耗尽', detail: 'edge-01 · open', severity: 'critical', status: 'open', occurred_at: '2026-09-03T08:00:00Z', asset_id: 'asset-1', asset_name: 'edge-01', target: 'alerts' }],
  monitoring_mode: 'ssh_agentless_near_realtime' as const,
};

beforeEach(() => {
  sessionStorage.setItem('sentinel_admin_token', 'test-token');
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => snapshot }));
});

describe('DashboardPreviewPage', () => {
  it('shows independent sections, retries only the failed one and withholds incomplete health', async () => {
    let finish!: (value: Response) => void;
    const services = new Promise<Response>(resolve => { finish = resolve; });
    const reads: string[] = [];
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      const part = new URL(url, 'http://localhost').searchParams.get('section')!;
      reads.push(part);
      if (part === 'operations') return Response.json({
        operations: snapshot.operations, attention_items: snapshot.attention_items, active_alerts: snapshot.active_alerts,
      });
      if (part === 'services') return services;
      if (reads.filter(key => key === 'history').length === 1) return Response.json({}, { status: 503 });
      return Response.json({ knowledge: snapshot.knowledge, recent_scans: snapshot.recent_scans });
    }));
    render(<DashboardPreviewPage onNavigate={vi.fn()} />);
    expect(await screen.findByText('数据库连接耗尽')).toBeVisible();
    expect(await screen.findByText('知识库与扫描任务读取失败')).toBeVisible();
    expect(screen.queryByText('需要关注')).toBeNull();
    expect(screen.queryByText('暂无趋势样本')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: /重\s*试/ }));
    expect(await screen.findByText('生产环境巡检')).toBeVisible();
    expect(screen.queryByText('需要关注')).toBeNull();
    await act(async () => finish(Response.json({
      assets: snapshot.assets, service_health: snapshot.service_health, catalog: snapshot.catalog,
      vulnerabilities: snapshot.vulnerabilities, resource_trends: snapshot.resource_trends,
    })));
    expect(await screen.findByText('需要关注')).toBeVisible();
    expect(reads.sort()).toEqual(['history', 'history', 'operations', 'services']);
  });
  it('preserves real zeros and breaks the trend at missing measurements', async () => {
    const sample = snapshot.resource_trends[0];
    vi.stubGlobal('fetch', vi.fn(async () => Response.json({ ...snapshot, resource_trends: [
      sample, { ...sample, cpu_percent: null }, { ...sample, cpu_percent: 0, memory_percent: null },
    ] })));
    const { container } = render(<DashboardPreviewPage onNavigate={vi.fn()} />);
    const chart = await screen.findByRole('img', { name: 'CPU 内存 磁盘资源趋势图' });
    expect(chart.querySelectorAll('circle')).toHaveLength(7);
    expect(chart.querySelectorAll('polyline')).toHaveLength(2);
    expect(chart.querySelectorAll('.preview-chart-area')).toHaveLength(2);
    expect(chart.querySelector('[fill="url(#overview-area-cpu_percent)"]')).toBeNull();
    expect(chart.querySelector('title:last-of-type')?.textContent).not.toContain('null%');
    expect(container.querySelector('.preview-chart-legend')).toHaveTextContent('CPU 0.0%内存 —');
    expect(chart.textContent).toContain('内存 —');
  });

  it('separates resource alerts and recent work, with no links around permissions', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({
      ...snapshot,
      active_alerts: [{ ...snapshot.active_alerts[0], metric: 'availability', value: 0, threshold: 1 }],
      attention_items: [{ ...snapshot.attention_items[0], kind: 'monitoring', title: 'edge-01 · availability', detail: '0.0 / 1.0' }],
    }) }));
    const navigate = vi.fn();
    render(<DashboardPreviewPage onNavigate={navigate} canNavigate={() => false} />);
    await screen.findByText('服务器资源告警');
    expect(screen.getAllByText(/服务器离线/).length).toBeGreaterThan(0);
    expect(screen.queryByText(/availability|0\.0 \/ 1\.0/)).not.toBeInTheDocument();
    expect(screen.getByText(/1 条严重或高危/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /告警中心|查看全部|进入服务监控|业务服务|进入漏洞治理|扫描|集群总览/ })).toBeNull();
    fireEvent.click(screen.getByText('生产环境巡检'));
    expect(navigate).not.toHaveBeenCalled();
  });

  it('keeps an active non-severe alert from showing an all-clear badge', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({
      ...snapshot, assets: { ...snapshot.assets, unknown: 0 },
      service_health: { ...snapshot.service_health, summary: { ...snapshot.service_health.summary, degraded: 0, unobserved: 0 } },
      operations: { ...snapshot.operations, active_alerts: 1, severe_alerts: 0, active_incidents: 0, failing_probes: 0 },
    }) }));
    render(<DashboardPreviewPage onNavigate={vi.fn()} />);
    expect(await screen.findByText('需要关注')).toBeInTheDocument();
  });

  it('lets read-only users open the scan list without offering to start scans', async () => {
    const navigate = vi.fn();
    render(<DashboardPreviewPage onNavigate={navigate} canNavigate={(_, action) => action !== 'write'} />);
    fireEvent.click(await screen.findByRole('button', { name: '任务列表' }));
    expect(navigate).toHaveBeenCalledWith('scans');
    expect(screen.queryByRole('button', { name: '发起扫描' })).toBeNull();
  });

  it('presents real operational data in the redesigned hierarchy', async () => {
    render(<ConfigProvider><DashboardPreviewPage onNavigate={vi.fn()} /></ConfigProvider>);

    expect(await screen.findByRole('heading', { name: '综合总览' })).toBeInTheDocument();
    expect(await screen.findByText('需要关注')).toBeInTheDocument();
    expect(screen.getByText('服务运行态势')).toBeInTheDocument();
    expect(screen.getByText('统一待办')).toBeInTheDocument();
    expect(screen.getByText('业务服务', { exact: true })).toBeInTheDocument();
    expect(screen.getByText('资源使用趋势')).toBeInTheDocument();
    expect(screen.getByRole('img', { name: 'CPU 内存 磁盘资源趋势图' })).toBeInTheDocument();
    expect(screen.getByText('数据库连接耗尽')).toBeInTheDocument();
    expect(screen.queryByText('服务器监控')).not.toBeInTheDocument();
  });

  it('keeps preview actions connected to existing pages', async () => {
    const onNavigate = vi.fn();
    render(<ConfigProvider><DashboardPreviewPage onNavigate={onNavigate} /></ConfigProvider>);

    await screen.findByText('生产环境巡检');
    fireEvent.click(screen.getByRole('button', { name: '进入服务监控' }));
    fireEvent.click(screen.getByRole('button', { name: '进入漏洞治理' }));
    fireEvent.click(screen.getByRole('button', { name: /Kubernetes/ }));
    fireEvent.click(screen.getByRole('button', { name: /服务器状态/ }));
    fireEvent.click(screen.getByRole('button', { name: '查看业务服务' }));
    fireEvent.click(screen.getByRole('button', { name: /当前待办/ }));

    expect(onNavigate).toHaveBeenNthCalledWith(1, 'observability');
    expect(onNavigate).toHaveBeenNthCalledWith(2, 'findings');
    expect(onNavigate).toHaveBeenNthCalledWith(3, 'kubernetes-clusters');
    expect(onNavigate).toHaveBeenNthCalledWith(4, 'server-monitoring');
    expect(onNavigate).toHaveBeenNthCalledWith(5, 'cmdb');
    expect(screen.getByRole('region', { name: '统一待办' })).toHaveFocus();
  });

  it('shows a recoverable error without leaving stale preview data', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('接口不可用')));
    render(<ConfigProvider><DashboardPreviewPage onNavigate={vi.fn()} /></ConfigProvider>);

    expect(await screen.findByText('总览数据读取失败')).toBeInTheDocument();
    expect(screen.queryByText('数据库连接耗尽')).not.toBeInTheDocument();
  });
});
