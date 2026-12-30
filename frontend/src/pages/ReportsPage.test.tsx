import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ConfigProvider } from 'antd';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ReportsPage } from './ReportsPage';

const report = {
  id: 'report-1', scan_task_id: 'scan-1', scan_task_name: '生产环境漏洞扫描',
  format: 'pdf', status: 'completed', asset_snapshot: [{ id: 'asset-1', name: 'web-01', host: '10.0.0.8' }],
  knowledge_version: 'openeuler-20260905', vulnerability_summary: { critical: 1, high: 2, medium: 0, low: 0, manual_confirmation: 1 },
  finding_snapshot: [{ asset_id: 'asset-1', asset_name: 'web-01', cve_id: 'CVE-2026-1001', severity: 'high', package_name: 'openssl', installed_version: '1.0', disposition_status: 'open' }],
  file_name: 'report.pdf', file_size: 2048, sha256: 'a'.repeat(64), error_message: null,
  download_count: 0, generated_by: 'admin', created_at: '2026-09-07T08:00:00Z',
  completed_at: '2026-09-07T08:00:02Z', audit_history: [],
};
const scan = {
  id: 'scan-1', name: '生产环境漏洞扫描', scan_type: 'comprehensive', status: 'completed',
  progress: 100, read_only: true, asset_ids: ['asset-1'], asset_snapshot: report.asset_snapshot,
  knowledge_release_id: 'release-1', knowledge_version: 'openeuler-20260905', rerun_of_id: null,
  result_summary: report.vulnerability_summary, findings: [], execution_log: [], error_message: null,
  started_at: '2026-09-07T07:59:00Z', finished_at: '2026-09-07T08:00:00Z',
  created_at: '2026-09-07T07:59:00Z', updated_at: '2026-09-07T08:00:00Z',
};

const response = (body: unknown) => ({ ok: true, status: 200, json: async () => body, blob: async () => new Blob() });

const reports = Array.from({ length: 23 }, (_, index) => ({
  ...report,
  id: `report-${index + 1}`,
  scan_task_name: `${index < 12 ? '生产' : '测试'}扫描 ${index + 1}`,
  asset_snapshot: index < 12 ? report.asset_snapshot : [{ id: 'asset-2', name: 'web-02', host: '10.0.0.9' }],
  format: index < 12 ? 'pdf' : 'docx',
  status: index < 12 ? 'completed' : 'failed',
}));

function reportPage(url: string, rows = reports) {
  const params = new URL(url, 'http://localhost').searchParams;
  const filtered = rows.filter(item => item.scan_task_name.includes(params.get('q') ?? '')
    && (!params.has('asset_id') || item.asset_snapshot[0].id === params.get('asset_id'))
    && (!params.has('status') || item.status === params.get('status'))
    && (!params.has('format') || item.format === params.get('format')));
  const offset = Number(params.get('offset'));
  return { total: filtered.length, items: filtered.slice(offset, offset + Number(params.get('limit'))),
    assets: rows.flatMap(item => item.asset_snapshot).filter((v, i, a) => a.findIndex(b => b.id === v.id) === i),
    summary: { total: rows.length, pdf: rows.filter(row => row.format === 'pdf').length,
      docx: rows.filter(row => row.format === 'docx').length, failed: rows.filter(row => row.status === 'failed').length } };
}
const firstPage = '/api/v1/reports?offset=0&limit=10';

async function openThirdPage() {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => Response.json(reportPage(url))));
  render(<ReportsPage canReadTasks={false} />);
  fireEvent.click(await screen.findByTitle('3'));
  expect(await screen.findByText('测试扫描 21')).toBeVisible();
}

describe('ReportsPage', () => {
  beforeEach(() => {
    sessionStorage.setItem('sentinel-session-token', 'test-token');
    vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(response(reportPage(firstPage, [report]))).mockResolvedValueOnce(response([scan])));
  });
  afterEach(() => { sessionStorage.clear(); vi.useRealTimers(); vi.unstubAllGlobals(); });

  it('keeps search and filters usable after an uncached query fails', async () => {
    const fetcher = vi.fn(async (url: string) => url.includes('q=SECOND')
      ? Response.json({ detail: '查询暂不可用' }, { status: 503 })
      : Response.json(reportPage(url)));
    vi.stubGlobal('fetch', fetcher);
    render(<ReportsPage canReadTasks={false} />);
    await screen.findByText('生产扫描 1');
    const search = screen.getByPlaceholderText('搜索任务、资产名或 IP');
    fireEvent.change(search, { target: { value: 'SECOND' } });
    await screen.findByText('查询暂不可用');
    expect(search).toBeVisible();
    expect(screen.getByText('全部资产')).toBeVisible();
    expect(screen.getByText('全部格式')).toBeVisible();
    expect(screen.getByText('全部状态')).toBeVisible();
    expect(screen.getByLabelText('刷新')).toBeEnabled();
    expect(screen.queryByText('生产扫描 1')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: /重\s*试/ }));
    await waitFor(() => expect(fetcher.mock.calls.filter(([url]) => url.includes('q=SECOND'))).toHaveLength(2));
    fireEvent.change(search, { target: { value: '' } });
    expect(await screen.findByText('生产扫描 1')).toBeVisible();
  });

  it('keeps the selected preview across a poll and never reopens it on the next page', async () => {
    vi.useFakeTimers();
    let rows = reports.slice(0, 11);
    const selected = rows[9];
    const fetcher = vi.fn(async (url: string) => Response.json(url.endsWith('/report-10')
      ? { ...selected, file_name: 'selected.pdf' } : reportPage(url, rows)));
    vi.stubGlobal('fetch', fetcher);
    render(<ConfigProvider theme={{ token: { motion: false } }}><ReportsPage canReadTasks={false} /></ConfigProvider>);
    await act(async () => vi.advanceTimersByTimeAsync(0));
    fireEvent.click(screen.getByLabelText('预览 生产扫描 10'));
    await act(async () => vi.advanceTimersByTimeAsync(0));
    rows = [{ ...selected, id: 'new', scan_task_name: '新增报告' }, ...rows];
    await act(async () => vi.advanceTimersByTimeAsync(31_000));
    expect(screen.getByText('新增报告')).toBeVisible();
    expect(screen.queryByLabelText('预览 生产扫描 10')).toBeNull();
    const panel = screen.getByRole('dialog', { name: '报告预览' });
    expect(panel).toHaveTextContent('生产扫描 10');
    expect(panel).toHaveTextContent('selected.pdf');
    fireEvent.click(within(panel).getByRole('button', { name: /close/i }));
    fireEvent.click(screen.getByTitle('2'));
    await act(async () => vi.advanceTimersByTimeAsync(500));
    expect(screen.getByLabelText('预览 生产扫描 10')).toBeVisible();
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it.each([403, 404, 410])('does not reuse selected list data after a preview returns %s', async status => {
    let denied = false;
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      if (url.includes('/reports?')) return Response.json(reportPage(url));
      return denied ? Response.json({ detail: '报告不可用' }, { status })
        : Response.json({ ...reports[0], file_name: 'selected.pdf' });
    }));
    render(<ConfigProvider theme={{ token: { motion: false } }}><ReportsPage canReadTasks={false} /></ConfigProvider>);
    fireEvent.click(await screen.findByLabelText('预览 生产扫描 1'));
    await screen.findByText('selected.pdf');
    denied = true;
    fireEvent.click(screen.getByLabelText('刷新'));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(screen.queryByText('selected.pdf')).toBeNull();
    fireEvent.click(screen.getByLabelText('刷新'));
    await screen.findByLabelText('预览 生产扫描 1');
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('starts new searches on page one even when matching 12 of 23 reports', async () => {
    await openThirdPage();
    fireEvent.change(screen.getByPlaceholderText('搜索任务、资产名或 IP'), { target: { value: '生产' } });
    expect(await screen.findByText('生产扫描 1')).toBeVisible();
    expect(screen.getAllByLabelText(/^预览 /)).toHaveLength(10);
    expect(screen.queryByTitle('3')).not.toBeInTheDocument();
  });

  it('keeps the filtered page on refresh and navigation until the search is cleared', async () => {
    const updated = reports.map(item => ({ ...item, scan_task_name: `${item.scan_task_name} 更新` }));
    let rows = reports;
    vi.stubGlobal('fetch', vi.fn(async (url: string) => Response.json(reportPage(url, rows))));
    const view = render(<ReportsPage canReadTasks={false} />);
    fireEvent.change(screen.getByPlaceholderText('搜索任务、资产名或 IP'), { target: { value: '生产' } });
    await screen.findByText('生产扫描 1');
    fireEvent.click(screen.getByTitle('2'));
    await screen.findByText('生产扫描 11');
    expect(screen.getAllByLabelText(/^预览 /)).toHaveLength(2);
    rows = updated;
    fireEvent.click(screen.getByLabelText('刷新'));
    expect(await screen.findByText('生产扫描 11 更新')).toBeVisible();
    view.unmount();
    render(<ReportsPage canReadTasks={false} />);
    expect(screen.getByPlaceholderText('搜索任务、资产名或 IP')).toHaveValue('生产');
    expect(screen.getByText('生产扫描 11 更新')).toBeVisible();
    expect(screen.getAllByLabelText(/^预览 /)).toHaveLength(2);
    fireEvent.change(screen.getByPlaceholderText('搜索任务、资产名或 IP'), { target: { value: '' } });
    expect(await screen.findByText('生产扫描 1 更新')).toBeVisible();
  });

  it.each([
    ['全部资产', 'web-01 · 10.0.0.8'],
    ['全部格式', 'PDF'],
    ['全部状态', '完成'],
  ])('starts on the first result page when changing %s', async (filter, option) => {
    await openThirdPage();
    fireEvent.mouseDown(screen.getByText(filter));
    fireEvent.click(await screen.findByText(option, { selector: '.ant-select-item-option-content' }));
    expect(await screen.findByText('生产扫描 1')).toBeVisible();
    expect(screen.getAllByLabelText(/^预览 /)).toHaveLength(10);
    expect(screen.queryByTitle('3')).not.toBeInTheDocument();
  });

  it('does not wait for task choices or show placeholder totals', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(Response.json(reportPage(firstPage, [report])))
      .mockReturnValue(new Promise(() => undefined)));
    const view = render(<ReportsPage />);
    expect(screen.queryByText('报告总数')).not.toBeInTheDocument();
    await screen.findByText(report.scan_task_name);
    view.unmount();
    render(<ReportsPage />);
    expect(screen.getByText(report.scan_task_name)).toBeVisible();
  });

  it('shows immutable report evidence and preview', async () => {
    vi.mocked(fetch).mockResolvedValueOnce(Response.json(report));
    render(<ConfigProvider><ReportsPage /></ConfigProvider>);
    expect(await screen.findByText('生产环境漏洞扫描')).toBeInTheDocument();
    expect(screen.getByText('openeuler-20260905')).toBeInTheDocument();
    expect(screen.getByText('1 / 2')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: '预览 生产环境漏洞扫描' }));
    expect(await screen.findByText('文件完整性')).toBeInTheDocument();
    expect(screen.getByText(/SHA-256/)).toBeInTheDocument();
  });
});
