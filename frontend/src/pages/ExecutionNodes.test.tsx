import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { ConfigProvider } from 'antd';
import { afterEach, expect, it, vi } from 'vitest';
import { ExecutionNodes } from './ExecutionNodes';

const node = { id: 'east01', name: 'east-01', pool: 'east', enabled: true, online: true,
  last_seen: '2027-01-01T12:00:00Z', capabilities: { services: ['gateway'], archives: [] } };
const data = { nodes: [node], jobs: [], active: 0, finished: 0 };
const response = (payload: unknown, status = 200) => Promise.resolve({
  ok: status < 400, status, json: async () => payload,
});
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

it('只在打开节点窗口时读取；无权限时清空已显示节点', async () => {
  let allowed = true;
  const fetcher = vi.fn(() => allowed ? response(data) : response({ detail: '权限不足' }, 403));
  vi.stubGlobal('fetch', fetcher);
  render(<ConfigProvider theme={{ token: { motion: false } }}><ExecutionNodes scope="test-one" /></ConfigProvider>);
  expect(fetcher).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: '执行节点' }));
  await waitFor(() => expect(screen.getByText('east-01')).toBeVisible(), { timeout: 6000 });
  allowed = false;
  fireEvent.click(screen.getByRole('button', { name: '刷新节点' }));
  await waitFor(() => expect(screen.queryByText('east-01')).toBeNull());
  await waitFor(() => expect(screen.getByText(/权限不足/)).toBeVisible(), { timeout: 6000 });
});

it('注册凭据仅在本次弹窗内显示，关闭清空', async () => {
  const fetcher = vi.fn((_url: RequestInfo, init?: RequestInit) => init?.method === 'POST'
    ? response({ id: 'lab', token: 'test-once-only' }, 201) : response(data));
  vi.stubGlobal('fetch', fetcher);
  render(<ConfigProvider theme={{ token: { motion: false } }}><ExecutionNodes scope="test-two" /></ConfigProvider>);
  fireEvent.click(screen.getByRole('button', { name: '执行节点' }));
  await screen.findByText('east-01');
  fireEvent.change(screen.getByLabelText('节点名称'), { target: { value: 'east-02' } });
  fireEvent.change(screen.getByLabelText('节点池'), { target: { value: 'east' } });
  fireEvent.click(screen.getByRole('button', { name: '登记节点' }));
  await waitFor(() => expect(screen.getByText('test-once-only')).toBeVisible(), { timeout: 6000 });
  fireEvent.click(screen.getByRole('button', { name: '已保存凭据' }));
  await waitFor(() => expect(screen.queryByText('test-once-only')).toBeNull());
  expect(fetcher.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(1);
});
