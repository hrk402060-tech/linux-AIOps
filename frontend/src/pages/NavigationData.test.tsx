import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { dashboardFixture } from '../test/dashboardFixture';
import { resetResources } from '../hooks/resourceStore';
import { AssetsPage } from './AssetsPage';
import { DashboardPage } from './DashboardPage';

vi.setConfig({ testTimeout: 20_000 });

const asset = {
  id: 'edge-1', name: '生产入口', host: '192.0.2.3', labels: [], status: 'online',
  environment: 'production', os_family: 'ubuntu', lifecycle_status: 'enabled',
};

function response(body: unknown, status = 200): Response {
  return { ok: status === 200, status, json: async () => body } as Response;
}

function assetPage(items: Array<Record<string, unknown>>, total = items.length) {
  return {
    items, total,
    metrics: {
      total: items.length,
      online: items.filter(item => item.status === 'online').length,
      production: items.filter(item => item.environment === 'production').length,
      unknown: items.filter(item => item.status === 'unknown').length,
    },
  };
}

afterEach(() => { resetResources(); vi.unstubAllGlobals(); });

it('renders the real dashboard from cache while refreshing, retaining it on a temporary error', async () => {
  const request = vi.fn().mockResolvedValue(response(dashboardFixture));
  vi.stubGlobal('fetch', request);
  const first = render(<DashboardPage onNavigate={vi.fn()} />);
  expect(screen.queryByText('0')).toBeNull();
  expect(screen.queryByText('暂无待办事项')).toBeNull();
  await screen.findByRole('button', { name: /服务器状态/ });
  first.unmount();
  let reject!: (error: Error) => void;
  request.mockReturnValueOnce(new Promise<Response>((_, fail) => { reject = fail; }));
  const view = render(<DashboardPage onNavigate={vi.fn()} />);
  const card = screen.getByRole('button', { name: /服务器状态/ });
  expect(card).toHaveTextContent('4');
  expect(request).toHaveBeenCalledTimes(3);
  fireEvent.click(screen.getByRole('button', { name: '刷新总览' }));
  expect(card).toBeEnabled();
  expect(view.container.querySelector('.ant-spin-blur, .is-loading')).toBeNull();
  await act(async () => reject(new Error('网络不可达')));
  expect(screen.getByText(/保留上次数据/)).toBeInTheDocument();
  expect(screen.getByText(/上次成功读取/)).toBeVisible();
  expect(screen.queryByText('需要关注')).toBeNull();
  expect(card).toBeVisible();
  request.mockResolvedValueOnce(response({ detail: '无权访问' }, 403));
  fireEvent.click(screen.getByRole('button', { name: /重\s*试/ }));
  await waitFor(() => expect(card).not.toBeInTheDocument());
  expect(screen.queryByText('暂无待办事项')).toBeNull();
  expect(screen.queryByText('正常数据源')).toBeNull();
  expect(request).toHaveBeenCalledTimes(7);
});

it('shows asset controls before data, then restores the filter, page and rows without a new request', async () => {
  const records = Array.from({ length: 11 }, (_, index) => ({ ...asset, id: `id-${index}`, name: `入口 ${index}` }));
  const request = vi.fn((input: RequestInfo | URL) => {
    const url = new URL(String(input), 'http://localhost');
    const offset = Number(url.searchParams.get('offset') ?? '0');
    return Promise.resolve(response(assetPage(offset === 0 ? records.slice(0, 10) : records.slice(10), records.length)));
  });
  vi.stubGlobal('fetch', request);
  const first = render(<AssetsPage />);
  const input = screen.getByPlaceholderText('搜索名称、地址、分组或标签');
  expect(screen.queryByText('暂无资产')).toBeNull();
  expect(first.container.querySelector('.metric-band')).not.toHaveTextContent('0');
  fireEvent.change(input, { target: { value: '入口' } });
  await waitFor(() => expect(request).toHaveBeenCalledTimes(2));
  expect(request.mock.calls[1][0]).toBe('/api/v1/assets?offset=0&limit=10&query=%E5%85%A5%E5%8F%A3');
  await screen.findByText('入口 0');
  fireEvent.click(screen.getByTitle('2'));
  await screen.findByText('入口 10');
  expect(request.mock.calls[2][0]).toBe('/api/v1/assets?offset=10&limit=10&query=%E5%85%A5%E5%8F%A3');
  first.unmount();
  render(<AssetsPage />);
  expect(screen.getByPlaceholderText('搜索名称、地址、分组或标签')).toHaveValue('入口');
  expect(screen.getByText('入口 10')).toBeVisible();
  expect(request).toHaveBeenCalledTimes(3);
});

it('keeps the asset form and list in place during a failed refresh and recovers without reloading the page', async () => {
  const request = vi.fn().mockResolvedValueOnce(response(assetPage([asset])))
    .mockRejectedValueOnce(new Error('网络不可达'))
    .mockResolvedValueOnce(response(assetPage([{ ...asset, name: '更新的名称' }])));
  vi.stubGlobal('fetch', request);
  render(<AssetsPage />);
  await screen.findByText(asset.name);
  fireEvent.click(screen.getByRole('button', { name: `编辑 ${asset.name}` }));
  const field = await screen.findByLabelText('资产名称');
  fireEvent.change(field, { target: { value: '正在编辑' } });
  fireEvent.click(screen.getByRole('button', { name: '刷新' }));
  expect(await screen.findByText(/保留上次数据/)).toBeVisible();
  expect(screen.getByText(/上次成功读取/)).toBeVisible();
  expect(screen.getByText(asset.name)).toBeVisible();
  expect(field).toHaveValue('正在编辑');
  fireEvent.click(screen.getByRole('button', { name: /重\s*试/ }));
  expect(await screen.findByText('更新的名称')).toBeVisible();
  expect(screen.queryByText(/上次成功读取/)).toBeNull();
  expect(field).toHaveValue('正在编辑');
});
