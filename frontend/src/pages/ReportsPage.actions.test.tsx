import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { ConfigProvider } from 'antd';
import { afterEach, expect, it, vi } from 'vitest';

import { AuditLogPage } from './AuditLogPage';
import { ReportsPage } from './ReportsPage';
import { resetResources } from '../hooks/resourceStore';

const endpoint = '/api/v1/reports';
const firstPage = `${endpoint}?offset=0&limit=10`;
const scan = { id: 'scan-1', name: '生产扫描', status: 'completed', asset_snapshot: [] };
const report = {
  id: 'report-1', scan_task_id: scan.id, scan_task_name: scan.name,
  asset_snapshot: [], vulnerability_summary: {}, format: 'docx', status: 'failed',
  created_at: '2026-12-21T14:00:00Z', download_count: 0, audit_history: [],
};

function reportPage(items: typeof report[]) {
  return Response.json({ items, total: items.length, assets: [],
    summary: { total: items.length, pdf: 0, docx: items.length, failed: items.filter(item => item.status === 'failed').length } });
}

function setup(write: () => Promise<Response>, initial = [report]) {
  let items = initial;
  const posts: Array<{url: string; payload: unknown}> = [];
  const fetcher = vi.fn(async (url: string, options: RequestInit) => {
    if (options.method === 'POST') {
      posts.push({ url, payload: JSON.parse(String(options.body)) });
      const response = await write();
      if (response.ok) items = [await response.clone().json()];
      return response;
    }
    return url === firstPage ? reportPage(items) : Response.json([scan]);
  });
  vi.stubGlobal('fetch', fetcher);
  render(<ConfigProvider theme={{ token: { motion: false } }}><ReportsPage /></ConfigProvider>);
  return { posts, fetcher };
}

async function createWordReport() {
  await waitFor(() => expect(screen.getByText('生成报告').closest('button')).toBeEnabled());
  fireEvent.click(screen.getByText('生成报告'));
  const drawer = within(await screen.findByRole('dialog'));
  fireEvent.mouseDown(drawer.getByLabelText('已完成扫描'));
  fireEvent.click(await screen.findByText(/生产扫描/, { selector: '.ant-select-item-option-content' }));
  fireEvent.click(drawer.getByText('Word'));
  fireEvent.click(drawer.getByText('生成报告'));
  return drawer;
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it('shows a failed report for HTTP 201 and offers retry on the recorded item', async () => {
  const { posts } = setup(async () => Response.json(report, { status: 201 }), []);
  await createWordReport();
  expect(await screen.findByText('报告生成失败')).toBeVisible();
  expect(screen.queryByText('报告已生成')).not.toBeInTheDocument();
  expect(await screen.findByLabelText('重试 生产扫描')).toBeEnabled();
  expect(posts).toEqual([{ url: endpoint, payload: { scan_task_id: scan.id, format: 'docx' } }]);
});

it('keeps task and Word after a 503 and submits the same values on explicit retry', async () => {
  const write = vi.fn()
    .mockResolvedValueOnce(Response.json({ detail: '暂时不可用' }, { status: 503 }))
    .mockResolvedValueOnce(Response.json({ ...report, status: 'completed' }, { status: 201 }));
  const { posts } = setup(write, []);
  const drawer = await createWordReport();
  await screen.findByText('暂时不可用');
  expect(drawer.getByText(/生产扫描/)).toBeVisible();
  expect(drawer.getByText('Word').closest('label')?.querySelector('input')).toBeChecked();
  expect(posts).toHaveLength(1);
  fireEvent.click(drawer.getByText('生成报告'));
  expect(await screen.findByText('报告已生成')).toBeVisible();
  expect(posts).toHaveLength(2);
  expect(posts[1].payload).toEqual({ scan_task_id: scan.id, format: 'docx' });
});

it('renders failed for HTTP 200 and releases the retry control', async () => {
  setup(async () => Response.json(report));
  fireEvent.click(await screen.findByLabelText('重试 生产扫描'));
  expect(await screen.findByText('报告重新生成失败')).toBeVisible();
  expect(screen.queryByText('报告已重新生成')).not.toBeInTheDocument();
  expect(screen.getByLabelText('重试 生产扫描')).toBeEnabled();
});

it('clears the rejected selection after a forbidden submit instead of offering it again', async () => {
  setup(async () => Response.json({ detail: '权限已撤销' }, { status: 403 }), []);
  await createWordReport();
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  fireEvent.click(screen.getByLabelText('刷新'));
  await waitFor(() => expect(screen.getByText('生成报告').closest('button')).toBeEnabled());
  fireEvent.click(screen.getByText('生成报告'));
  const drawer = within(await screen.findByRole('dialog'));
  expect(drawer.queryByText(/生产扫描/)).not.toBeInTheDocument();
  expect(drawer.getByText('PDF').closest('label')?.querySelector('input')).toBeChecked();
});

it('does not read scan options or allow writes when reports are read-only', async () => {
  const fetcher = vi.fn(async () => reportPage([report]));
  vi.stubGlobal('fetch', fetcher);
  render(<ReportsPage canWrite={false} />);
  expect(await screen.findByLabelText('预览 生产扫描')).toBeVisible();
  expect(screen.queryByLabelText('重试 生产扫描')).not.toBeInTheDocument();
  expect(screen.queryByText('生成报告')).not.toBeInTheDocument();
  expect(fetcher).toHaveBeenCalledOnce();
});

it('keeps an authorized report retry available when the scan choices are forbidden', async () => {
  let attempts = 0;
  vi.stubGlobal('fetch', vi.fn(async (url: string, options: RequestInit) => {
    if (url === '/api/v1/scan-tasks') return Response.json({ detail: '任务权限已撤销' }, { status: 403 });
    if (options.method === 'POST') {
      attempts++;
      return Response.json(report);
    }
    return reportPage([report]);
  }));
  render(<ReportsPage />);
  await screen.findByText('任务权限已撤销');
  expect(screen.getByText('生成报告').closest('button')).toBeDisabled();
  fireEvent.click(screen.getByLabelText('重试 生产扫描'));
  expect(attempts).toBe(1);
  await screen.findByText('报告重新生成失败');
});

it('shows the confirmed retry result when the subsequent list request fails', async () => {
  vi.stubGlobal('fetch', vi.fn()
    .mockResolvedValueOnce(reportPage([report]))
    .mockResolvedValueOnce(Response.json({ ...report, status: 'completed' }))
    .mockResolvedValueOnce(Response.json({ detail: '刷新失败' }, { status: 503 })));
  render(<ReportsPage canReadTasks={false} />);
  fireEvent.click(await screen.findByLabelText('重试 生产扫描'));
  await screen.findByText('报告已重新生成');
  await screen.findByText('报告数据刷新失败，已保留上次数据');
  expect(screen.getByLabelText('下载 生产扫描')).toBeEnabled();
  expect(screen.queryByLabelText('重试 生产扫描')).not.toBeInTheDocument();
});

it('clears a revoked report before the list can be revalidated after a forbidden download', async () => {
  const fetcher = vi.fn()
    .mockResolvedValueOnce(reportPage([{ ...report, status: 'completed' }]))
    .mockResolvedValueOnce(Response.json({}, { status: 403 }))
    .mockReturnValue(new Promise(() => undefined));
  vi.stubGlobal('fetch', fetcher);
  render(<ReportsPage canReadTasks={false} />);
  fireEvent.click(await screen.findByLabelText('下载 生产扫描'));
  await screen.findByText('报告下载失败');
  expect(screen.queryByLabelText('预览 生产扫描')).toBeNull();
  expect(fetcher.mock.calls.map(([url]) => url)).toEqual([firstPage, `${endpoint}/report-1/download`, firstPage]);
});

it('discards an outstanding download after the session changes', async () => {
  const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => undefined);
  let release!: (blob: Blob) => void;
  const blob = vi.fn(() => new Promise<Blob>(resolve => { release = resolve; }));
  vi.stubGlobal('fetch', vi.fn(async (url: string) => url.endsWith('/download')
    ? { ok: true, status: 200, blob }
    : reportPage([{ ...report, status: 'completed' }])));
  const view = render(<ReportsPage canReadTasks={false} />);
  fireEvent.click(await screen.findByLabelText('下载 生产扫描'));
  await waitFor(() => expect(blob).toHaveBeenCalledOnce());
  view.unmount();
  resetResources();
  await act(async () => release(new Blob(['document'])));
  expect(click).not.toHaveBeenCalled();
});

it('guards repeated retries per report until the pending POST completes', async () => {
  let release!: (result: Response) => void;
  const pending = new Promise<Response>(resolve => { release = resolve; });
  const { posts } = setup(() => pending, [report, { ...report, id: 'report-2', scan_task_name: '开发扫描' }]);
  const button = await screen.findByLabelText('重试 生产扫描');
  fireEvent.click(button);
  fireEvent.click(button);
  expect(posts).toHaveLength(1);
  expect(button).toBeDisabled();
  expect(screen.getByLabelText('重试 开发扫描')).toBeEnabled();
  await act(async () => release(Response.json({ ...report, status: 'completed' })));
  expect(await screen.findByText('报告已重新生成')).toBeVisible();
  expect(await screen.findByLabelText('下载 生产扫描')).toBeEnabled();
});

it('refreshes the report and a recently visited audit log after a successful download GET', async () => {
  const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => undefined);
  vi.stubGlobal('URL', class extends URL {
    static createObjectURL() { return 'blob:report'; }
    static revokeObjectURL = vi.fn();
  });
  let count = 0;
  let audits = 0;
  let lists = 0;
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url.startsWith('/api/v1/audit-log')) {
      audits++;
      return Response.json({ total: 1, items: [{ id: 'a', source: 'report', action: count ? 'downloaded' : 'generated',
        operator: 'admin', detail: '报告', target: report.id, occurred_at: report.created_at }] });
    }
    if (url.endsWith('/download')) {
      count++;
      return new Response('file');
    }
    lists++;
    return reportPage([{ ...report, status: 'completed', download_count: count }]);
  }));
  const page = render(<AuditLogPage />);
  await screen.findByText('generated');
  page.rerender(<ReportsPage canReadTasks={false} />);
  fireEvent.click(await screen.findByLabelText('下载 生产扫描'));
  await screen.findByText('1', { selector: 'td' });
  expect(click).toHaveBeenCalledOnce();
  expect(lists).toBe(2);
  page.rerender(<AuditLogPage />);
  await screen.findByText('downloaded');
  expect(audits).toBe(2);
});
