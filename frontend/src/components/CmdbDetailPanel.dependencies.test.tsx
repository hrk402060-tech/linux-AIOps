import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { ConfigProvider } from 'antd';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { resetResources } from '../hooks/resourceStore';
import { assets, tree } from '../test/cmdbFixtures';
import type { CmdbServiceDependency } from '../types/cmdb';
import { flattenCmdbTree } from './CmdbCatalogTree';
import { CmdbDetailPanel } from './CmdbDetailPanel';

const data = structuredClone(tree.businesses);
const services = data[0].applications[0].services;
services.push({ ...services[0], id: 'service-2', name: '库存服务', code: 'STOCK', apis: [], assets: [] });
const rows = flattenCmdbTree(data).filter((row) => row.type === 'service');
const one: CmdbServiceDependency = {
  id: 'relation-a', source_service_id: services[0].id, source_service_name: services[0].name,
  target_service_id: services[1].id, target_service_name: services[1].name,
  dependency_type: 'calls', status: 'active', description: null, created_at: '', updated_at: '',
};
const panel = (index = 0, canWrite = true) => <ConfigProvider theme={{ token: { motion: false } }}>
  <CmdbDetailPanel key={rows[index].key} row={rows[index]} services={services} assets={assets} canWrite={canWrite}
    onClose={vi.fn()} onBind={vi.fn()} onEdit={vi.fn()} onRestore={vi.fn()} onUnbind={vi.fn()} />
</ConfigProvider>;
const region = () => within(screen.getByRole('region', { name: '服务依赖' }));
const click = (name: string | RegExp) => fireEvent.click(region().getByRole('button', { name }));
const response = (value: unknown, status = 200) => Response.json(value, { status });
const direction = '当前服务 → 库存服务';
afterEach(() => { vi.unstubAllGlobals(); });

describe('服务依赖的按需读取', () => {
  it('主动加载一次后，重开立即显示；换服务和换身份不会带入原数据', async () => {
    const read = vi.fn().mockResolvedValueOnce(response([one]));
    vi.stubGlobal('fetch', read);
    const view = render(panel(0, false));
    expect(read).not.toHaveBeenCalled();
    click('加载依赖');
    expect(await region().findByText(direction)).toBeVisible();
    view.rerender(panel(1, false));
    expect(region().queryByText(direction)).toBeNull();
    view.rerender(panel(0, false));
    expect(region().queryByText(direction)).not.toBeNull();
    expect(read).toHaveBeenCalledTimes(1);
    view.unmount();
    resetResources();
    render(panel(0, false));
    expect(region().queryByText(direction)).toBeNull();
    expect(read).toHaveBeenCalledTimes(1);
  });

  it('刷新失败保留已读关系和时效，重试成功后才能显示空表', async () => {
    const read = vi.fn().mockResolvedValueOnce(response([one]))
      .mockResolvedValueOnce(response({ detail: '稍后再试' }, 503)).mockResolvedValueOnce(response([]));
    vi.stubGlobal('fetch', read);
    render(panel());
    click('加载依赖');
    await region().findByText(direction);
    await act(async () => { click('加载依赖'); });
    expect(region().getByText(direction)).toBeVisible();
    expect(region().queryByText(/上次成功读取/)).not.toBeNull();
    click(/^重\s*试$/);
    expect(await region().findByText('尚未登记服务依赖')).toBeVisible();
    expect(region().queryByText(direction)).toBeNull();
  });

  it('拒绝访问立即清掉已读关系和写操作', async () => {
    const read = vi.fn().mockResolvedValueOnce(response([one]))
      .mockResolvedValueOnce(response({ detail: '已无权限' }, 403));
    vi.stubGlobal('fetch', read);
    render(panel());
    click('加载依赖');
    await region().findByText(direction);
    await act(async () => { click('加载依赖'); });
    expect(region().queryByText(direction)).toBeNull();
    expect(region().queryByRole('button', { name: '添加依赖' })).toBeNull();
  });

  it('停用只提交一次，后续校验未完成时先展示写入确认的状态', async () => {
    let save!: (value: Response) => void;
    let refresh!: (value: Response) => void;
    const request = vi.fn().mockResolvedValueOnce(response([one]))
      .mockReturnValueOnce(new Promise<Response>(resolve => { save = resolve; }))
      .mockReturnValueOnce(new Promise<Response>(resolve => { refresh = resolve; }));
    vi.stubGlobal('fetch', request);
    render(panel());
    click('加载依赖');
    await region().findByText(direction);
    const button = region().getByRole('button', { name: '停用' });
    fireEvent.click(button); fireEvent.click(button);
    expect(request).toHaveBeenCalledTimes(2);
    expect(request.mock.calls[1][1].method).toBe('PATCH');
    const saved = { ...one, status: 'disabled' };
    await act(async () => save(response(saved)));
    expect(region().getByText('已停用')).toBeVisible();
    expect(request).toHaveBeenCalledTimes(3);
    await act(async () => refresh(response([saved])));
    expect(region().getAllByText(direction)).toHaveLength(1);
  });

  it('切换身份取消旧请求，返回迟到结果也不能更新新身份', async () => {
    let finish!: (value: Response) => void;
    const request = vi.fn().mockReturnValueOnce(new Promise<Response>(resolve => { finish = resolve; }))
      .mockResolvedValueOnce(response([]));
    vi.stubGlobal('fetch', request);
    const view = render(panel());
    click('加载依赖');
    view.unmount();
    resetResources();
    expect(request.mock.calls[0][1].signal.aborted).toBe(true);
    render(panel(0, false));
    click('加载依赖');
    await region().findByText('尚未登记服务依赖');
    await act(async () => finish(response([one])));
    expect(region().queryByText(direction)).toBeNull();
  });
});
