import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { ConfigProvider } from 'antd';
import { afterEach, expect, it, vi } from 'vitest';
import App from './App';
import { admin } from './test/cmdbFixtures';
import { dashboardFixture } from './test/dashboardFixture';

// xterm checks for canvas when App is imported. jsdom has no rendering context.
const canvasProbe = vi.hoisted(() => vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null));
canvasProbe.mockRestore();

const asset = {
  id: 'edge-1', name: '生产入口', host: '192.0.2.3', labels: [], status: 'online',
  environment: 'production', os_family: 'ubuntu', lifecycle_status: 'enabled',
};

function assetPage(items: Array<typeof asset>) {
  return {
    items, total: items.length,
    metrics: {
      total: items.length,
      online: items.filter(item => item.status === 'online').length,
      production: items.filter(item => item.environment === 'production').length,
      unknown: items.filter(item => item.status === 'unknown').length,
    },
  };
}

function menuItem(name: string): HTMLElement {
  return within(screen.getByLabelText('主导航')).getByText(name);
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
});

it('慢网下通过主导航反复切换，复用预加载和在途刷新，故障重试保留筛选及编辑草稿', async () => {
  // Keep the navigation sequence within one freshness window even on slower CI workers.
  vi.spyOn(Date, 'now').mockReturnValue(Date.now());
  const pending: Array<(response: Response) => void> = [];
  const unexpected: string[] = [];
  const dashboardReads: string[] = [];
  const assetReads: string[] = [];
  vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const request = `${init?.method ?? 'GET'} ${input}`;
    switch (request) {
      case 'GET /api/v1/auth/me': return Response.json(admin);
      case 'GET /api/v1/system/preferences': return Response.json({
        platform_name: '离线测试', timezone: 'Asia/Shanghai', display_density: 'comfortable', default_page: 'dashboard',
      });
      case 'GET /api/v1/dashboard?section=operations':
      case 'GET /api/v1/dashboard?section=services':
      case 'GET /api/v1/dashboard?section=history':
        dashboardReads.push(request.split('=')[1]);
        return Response.json(dashboardFixture);
      case 'GET /api/v1/credentials': return Response.json([]);
      default:
        if (request.startsWith('GET /api/v1/assets?')) {
          assetReads.push(String(input));
          return new Promise(resolve => pending.push(resolve));
        }
        unexpected.push(request);
        return Response.json({ detail: '未配置的测试请求' }, { status: 404 });
    }
  });
  const { container } = render(<ConfigProvider theme={{ token: { motion: false } }}><App /></ConfigProvider>);
  const search = () => screen.getByPlaceholderText('搜索名称、地址、分组或标签');
  const roundTrip = () => {
    fireEvent.click(menuItem('综合总览'));
    expect(screen.getByText('服务器状态').closest('button')).toHaveTextContent('4');
    fireEvent.click(menuItem('服务器资产'));
    expect(search()).toBeEnabled();
    expect(container.querySelector('.ant-spin-blur, .is-loading, .auth-loading')).toBeNull();
  };

  await screen.findByRole('button', { name: /服务器状态/ });
  fireEvent.mouseEnter(menuItem('服务器资产'));
  await waitFor(() => expect(pending).toHaveLength(1));
  fireEvent.click(menuItem('服务器资产'));
  expect(search()).toBeEnabled();
  expect(screen.queryByText('暂无资产')).toBeNull();
  expect(container.querySelector('.metric-band')).not.toHaveTextContent('0');
  expect(assetReads).toEqual(['/api/v1/assets?offset=0&limit=10']);
  roundTrip();
  expect(pending).toHaveLength(1);
  await act(async () => pending[0](Response.json(assetPage([asset]))));
  expect(await screen.findByText(asset.name)).toBeVisible();

  fireEvent.change(search(), { target: { value: '入口' } });
  await waitFor(() => expect(pending).toHaveLength(2));
  expect(assetReads[1]).toBe('/api/v1/assets?offset=0&limit=10&query=%E5%85%A5%E5%8F%A3');
  await act(async () => pending[1](Response.json(assetPage([asset]))));
  expect(screen.getByText(asset.name)).toBeVisible();
  fireEvent.click(screen.getByLabelText('刷新'));
  await waitFor(() => expect(pending).toHaveLength(3));
  roundTrip();
  expect(search()).toHaveValue('入口');
  expect(screen.getByText(asset.name)).toBeVisible();
  fireEvent.click(screen.getByLabelText(`编辑 ${asset.name}`));
  const field = await screen.findByLabelText('资产名称');
  fireEvent.change(field, { target: { value: '正在编辑' } });
  expect(pending).toHaveLength(3);
  await act(async () => pending[2](Response.json({ detail: '暂时不可用' }, { status: 503 })));
  expect(await screen.findByText(/保留上次数据/)).toBeVisible();
  expect(screen.getByText(/上次成功读取/)).toBeVisible();
  expect(screen.getByText(asset.name)).toBeVisible();
  expect(field).toHaveValue('正在编辑');
  fireEvent.click(screen.getByText(/^重\s*试$/));
  await waitFor(() => expect(pending).toHaveLength(4));
  expect(assetReads[3]).toBe('/api/v1/assets?offset=0&limit=10&query=%E5%85%A5%E5%8F%A3');
  await act(async () => pending[3](Response.json(assetPage([{ ...asset, name: '更新入口' }]))));
  expect(await screen.findByText('更新入口')).toBeVisible();
  expect(screen.queryByText(/保留上次数据/)).toBeNull();
  expect(search()).toHaveValue('入口');
  expect(field).toBeInTheDocument();
  expect(field).toHaveValue('正在编辑');
  expect(pending).toHaveLength(4);
  expect(dashboardReads.sort()).toEqual(['history', 'operations', 'services']);
  expect(unexpected).toEqual([]);
}, 60_000);
