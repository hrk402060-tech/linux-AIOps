import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { ConfigProvider } from 'antd';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { Asset } from '../types/asset';
import { AssetsPage } from './AssetsPage';

vi.setConfig({ testTimeout: 20_000 });

const asset: Asset = {
  id: 'asset-1', name: 'node-01', host: '192.0.2.10', ssh_port: 22,
  os_family: 'auto', environment: 'test', group_name: '测试环境', labels: ['database'],
  credential_id: null, credential: null, status: 'unknown', lifecycle_status: 'enabled',
  lifecycle_reason: null, lifecycle_operator: null, archived_at: null, latency_ms: null,
  check_message: null, last_checked_at: null, created_at: '', updated_at: '',
};

const unavailable = () => Response.json({ detail: '资产保存服务暂时不可用' }, { status: 503 });
function assetPage(items: Asset[]) {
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

async function openDrawer(action = `编辑 ${asset.name}`) {
  const fetchMock = vi.fn().mockResolvedValueOnce(Response.json(assetPage([asset])));
  vi.stubGlobal('fetch', fetchMock);
  render(<ConfigProvider theme={{ token: { motion: false } }}><AssetsPage /></ConfigProvider>);
  await screen.findByText(asset.name);
  fireEvent.click(screen.getByRole('button', { name: action }));
  const drawer = within(await screen.findByRole('dialog'));
  const save = drawer.getByRole('button', { name: /保\s*存/ });
  fireEvent.change(drawer.getByLabelText('资产名称'), { target: { value: 'node-02' } });
  return { drawer, save, fetchMock };
}

afterEach(() => { vi.unstubAllGlobals(); });

describe('Asset save failures', () => {
  it('keeps the edit after a failed PATCH and a list refresh until a manual retry succeeds', async () => {
    const { drawer, save, fetchMock } = await openDrawer();
    fetchMock.mockResolvedValueOnce(unavailable());
    fireEvent.click(save);
    await screen.findByText('资产保存服务暂时不可用');
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(fetchMock.mock.calls[1][0]).toBe('/api/v1/assets/asset-1');
    expect(fetchMock.mock.calls[1][1].method).toBe('PATCH');
    expect(drawer.getByLabelText('资产名称')).toHaveValue('node-02');
    expect(drawer.getByLabelText('主机地址')).toHaveValue(asset.host);
    expect(drawer.getByLabelText('资产分组')).toHaveValue(asset.group_name);
    fetchMock.mockResolvedValueOnce(Response.json(assetPage([{ ...asset, name: 'updated-by-server' }])));
    fireEvent.click(screen.getByRole('button', { name: '刷新' }));
    await screen.findByText('updated-by-server');
    expect(drawer.getByLabelText('资产名称')).toHaveValue('node-02');

    const updated = { ...asset, name: 'node-02' };
    fetchMock.mockResolvedValueOnce(Response.json(updated)).mockResolvedValueOnce(Response.json(assetPage([updated])));
    fireEvent.click(save);
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(await screen.findByText(updated.name)).toBeInTheDocument();
    expect(fetchMock.mock.calls[3][1].body).toBe(fetchMock.mock.calls[1][1].body);
  });

  it('keeps new server fields after POST fails but discards secrets and clears cancelled drafts', async () => {
    const { drawer, save, fetchMock } = await openDrawer('新建资产');
    fetchMock.mockResolvedValueOnce(unavailable());
    fireEvent.change(drawer.getByLabelText('主机地址'), { target: { value: '192.0.2.11' } });
    fireEvent.change(drawer.getByLabelText('SSH 用户名'), { target: { value: 'ops' } });
    fireEvent.change(drawer.getByLabelText('SSH 密码'), { target: { value: 'test-only' } });
    fireEvent.click(save);
    await screen.findByText('资产保存服务暂时不可用');
    expect(fetchMock.mock.calls[1][1].method).toBe('POST');
    expect(drawer.getByLabelText('SSH 密码')).toHaveValue('');
    expect(drawer.getByLabelText('资产名称')).toHaveValue('node-02');
    expect(drawer.getByLabelText('主机地址')).toHaveValue('192.0.2.11');
    expect(drawer.getByLabelText('SSH 用户名')).toHaveValue('ops');
    fireEvent.click(save);
    await drawer.findByText('请输入 SSH 密码或私钥');
    expect(fetchMock).toHaveBeenCalledTimes(2);
    fireEvent.click(drawer.getByRole('button', { name: /取\s*消/ }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: '新建资产' }));
    const reopened = within(await screen.findByRole('dialog'));
    expect(reopened.getByLabelText('资产名称')).toHaveValue('');
    expect(reopened.getByLabelText('SSH 用户名')).toHaveValue('');
    expect(reopened.getByLabelText('SSH 密码')).toHaveValue('');
  });

  it('submits once while waiting for a slow save and drops the draft on loss of access', async () => {
    const { drawer, save, fetchMock } = await openDrawer();
    let finish!: (response: Response) => void;
    fetchMock.mockReturnValueOnce(new Promise<Response>(resolve => { finish = resolve; }));
    fireEvent.click(save);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    fireEvent.submit(drawer.getByLabelText('资产名称').closest('form')!);
    await act(async () => { finish(Response.json({ detail: '权限不足' }, { status: 403 })); });
    await screen.findByText('权限不足');
    expect(fetchMock).toHaveBeenCalledTimes(2);
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  });
});
