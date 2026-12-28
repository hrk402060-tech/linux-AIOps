import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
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
    expect(screen.queryByRole('button', { name: /告警中心|进入服务监控|业务服务|进入漏洞治理|扫描|集群总览/ })).toBeNull();
    expect(screen.getByRole('button', { name: '查看全部' })).toBeInTheDocument();
    fireEvent.click(screen.getByText('生产环境巡检'));
    expect(navigate).not.toHaveBeenCalled();
  });

  it('shows the true total and labels the five actually visible attention items', async () => {
    const preview = Array.from({ length: 12 }, (_, index) => ({
      ...snapshot.attention_items[0], id: `todo-${index + 1}`, title: `待办 ${index + 1}`,
      severity: index < 5 ? 'critical' : 'high',
      occurred_at: new Date(Date.UTC(2026, 8, 3, 8, 0, 30 - index)).toISOString(),
    }));
    vi.stubGlobal('fetch', vi.fn(async (input: unknown) => {
      const url = String(input);
      if (url.includes('/api/v1/dashboard/attention')) return { ok: true, status: 200, json: async () => ({ items: [], total: 27 }) };
      if (url.includes('section=operations')) return { ok: true, status: 200, json: async () => ({ ...snapshot, attention_items: preview, attention_total: 27 }) };
      return { ok: true, status: 200, json: async () => snapshot };
    }));
    render(<DashboardPreviewPage onNavigate={vi.fn()} />);
    await screen.findByText('待办 1');
    const kpi = screen.getByRole('button', { name: /当前待办/ });
    expect(within(kpi).getByText('27')).toBeInTheDocument();
    expect(within(kpi).getByText(/当前展示 5 条/)).toBeInTheDocument();
    expect(screen.getByText('待办 5')).toBeInTheDocument();
    expect(screen.queryByText('待办 6')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '还有 22 项待办，查看全部' })).toBeInTheDocument();
  });

  it('orders attention by severity and then newest first', async () => {
    const base = snapshot.attention_items[0];
    const items = [
      { ...base, id: 'medium-new', title: '中危最新', severity: 'medium', occurred_at: '2026-09-03T10:00:00Z' },
      { ...base, id: 'critical-old', title: '严重较旧', severity: 'critical', occurred_at: '2026-09-03T08:00:00Z' },
      { ...base, id: 'critical-new', title: '严重最新', severity: 'critical', occurred_at: '2026-09-03T09:00:00Z' },
      { ...base, id: 'high-new', title: '高危较新', severity: 'high', occurred_at: '2026-09-03T09:30:00Z' },
      { ...base, id: 'high-old', title: '高危较旧', severity: 'high', occurred_at: '2026-09-03T08:30:00Z' },
    ];
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ ...snapshot, attention_items: items, attention_total: items.length }) })));
    render(<DashboardPreviewPage onNavigate={vi.fn()} />);
    await screen.findByText('严重较旧');
    const order = [...document.querySelectorAll('.preview-todo-list .preview-todo-row strong')].map((node) => node.textContent);
    expect(order).toEqual(['严重最新', '严重较旧', '高危较新', '高危较旧', '中危最新']);
  });

  it('keeps the previous attention page on failure, retries locally, filters by kind and jumps to incidents and probes', async () => {
    const kinds = ['incident', 'probe', 'alert', 'monitoring', 'task'] as const;
    const targets: Record<string, string> = { alert: 'alerts', incident: 'incidents', monitoring: 'observability', task: 'automation', probe: 'probes' };
    const statuses: Record<string, string> = { incident: 'in_progress', probe: 'error', alert: 'open', monitoring: 'triggered', task: 'failed' };
    const items = Array.from({ length: 27 }, (_, index) => {
      const kind = kinds[index % kinds.length];
      return {
        ...snapshot.attention_items[0], id: `item-${index + 1}`, kind, title: `待办 ${String(index + 1).padStart(2, '0')}`,
        target: targets[kind], status: statuses[kind], severity: ['critical', 'high', 'medium'][index % 3],
        occurred_at: new Date(Date.UTC(2026, 8, 3, 8, 0, 0) - index * 60_000).toISOString(),
      };
    });
    let failPageTwo = true;
    const fetchMock = vi.fn(async (input: unknown) => {
      const url = new URL(String(input), 'http://test.local');
      if (url.pathname === '/api/v1/dashboard/attention') {
        const kind = url.searchParams.get('kind') ?? 'all';
        const offset = Number(url.searchParams.get('offset') ?? 0);
        const limit = Number(url.searchParams.get('limit') ?? 20);
        if (kind === 'all' && offset === 20 && failPageTwo) {
          failPageTwo = false;
          return { ok: false, status: 503, json: async () => ({ detail: '分页读取失败' }) };
        }
        const filtered = kind === 'all' ? items : items.filter((item) => item.kind === kind);
        return { ok: true, status: 200, json: async () => ({ items: filtered.slice(offset, offset + limit), total: filtered.length }) };
      }
      if (url.pathname === '/api/v1/dashboard' && url.searchParams.get('section') === 'operations') {
        return { ok: true, status: 200, json: async () => ({ ...snapshot, attention_items: items.slice(0, 12), attention_total: 27 }) };
      }
      return { ok: true, status: 200, json: async () => snapshot };
    });
    vi.stubGlobal('fetch', fetchMock);
    const navigate = vi.fn();
    render(<DashboardPreviewPage onNavigate={navigate} />);
    await screen.findByText('待办 01');

    fireEvent.click(screen.getByRole('button', { name: '查看全部' }));
    let drawer = await screen.findByRole('dialog');
    expect(within(drawer).getByText('共 27 项')).toBeInTheDocument();
    expect(within(drawer).getByText('待办 01')).toBeInTheDocument();
    expect((drawer.querySelector('.attention-drawer-row') as HTMLElement).textContent).toContain('待办 01');

    const pageTwo = drawer.querySelector<HTMLElement>('.ant-pagination-item-2');
    expect(pageTwo).not.toBeNull();
    fireEvent.click(pageTwo as HTMLElement);
    await waitFor(() => expect(within(drawer).getByRole('alert')).toHaveTextContent('全部待办刷新失败'));
    expect(within(drawer).getByText('待办 01')).toBeInTheDocument();
    expect(within(drawer).queryByText('待办 21')).not.toBeInTheDocument();

    fireEvent.click(within(drawer).getByRole('button', { name: /重\s*试/ }));
    expect(await within(drawer).findByText('待办 21')).toBeInTheDocument();
    await waitFor(() => expect(within(drawer).queryByText('待办 01')).not.toBeInTheDocument());

    fireEvent.click(within(drawer).getByRole('radio', { name: '故障' }));
    expect(await within(drawer).findByText('待办 06')).toBeInTheDocument();
    expect(within(drawer).queryByText('待办 02')).not.toBeInTheDocument();
    expect(within(drawer).getByText('共 6 项')).toBeInTheDocument();
    fireEvent.click(within(drawer).getByRole('button', { name: /待办 01/ }));
    expect(navigate).toHaveBeenLastCalledWith('incidents');

    fireEvent.click(screen.getByRole('button', { name: '查看全部' }));
    drawer = await screen.findByRole('dialog');
    fireEvent.click(within(drawer).getByRole('radio', { name: '拨测' }));
    expect(await within(drawer).findByText('待办 02')).toBeInTheDocument();
    expect(within(drawer).queryByText('待办 01')).not.toBeInTheDocument();
    fireEvent.click(within(drawer).getByRole('button', { name: /待办 02/ }));
    expect(navigate).toHaveBeenLastCalledWith('probes');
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
