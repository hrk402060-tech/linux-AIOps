import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ConfigProvider } from 'antd';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { AssetPage } from '../api/assets';
import type { Asset } from '../types/asset';
import { AssetsPage } from './AssetsPage';

vi.setConfig({ testTimeout: 45_000 });

const asset = {
  id: 'asset-1',
  name: 'openEuler 核心数据库',
  host: '10.20.0.15',
  ssh_port: 22,
  os_family: 'openeuler' as const,
  environment: 'production' as const,
  group_name: '核心业务',
  credential_id: null,
  credential: null,
  labels: ['database'],
  status: 'unknown' as const,
  lifecycle_status: 'enabled' as const, lifecycle_reason: null,
  lifecycle_operator: null, archived_at: null,
  latency_ms: null,
  check_message: null,
  last_checked_at: null,
  created_at: '2026-09-03T08:00:00Z',
  updated_at: '2026-09-03T08:00:00Z',
};

function response(body: unknown, status = 200) {
  return { ok: status >= 200 && status < 300, status, json: async () => body };
}

function assetPage(items: readonly unknown[] = [asset], overrides: Partial<AssetPage> = {}): AssetPage {
  const list = items as Asset[];
  return {
    items: list,
    total: overrides.total ?? list.length,
    metrics: {
      total: list.length,
      online: list.filter(item => item.status === 'online').length,
      production: list.filter(item => item.environment === 'production').length,
      unknown: list.filter(item => item.status === 'unknown').length,
      ...overrides.metrics,
    },
  };
}

const cleanupPreview = { asset_id: asset.id, allowed: true, reason: null,
  confirmation_phrase: 'DELETE asset-1', scan_tasks: 0, shared_scan_tasks: 0,
  vulnerability_findings: 0, vulnerability_cases: 0, reports: 0,
  monitoring_records: 0, terminal_sessions: 0, agent_recommendations: 0 };
async function moreAction(assetName: string, action: string) {
  fireEvent.click(await screen.findByRole('button', { name: `更多操作 ${assetName}` }));
  fireEvent.click(await screen.findByRole('menuitem', { name: action }));
}
async function showCleanup(overrides: Partial<typeof cleanupPreview> = {}) {
  const fetchMock = vi.fn().mockResolvedValueOnce(response(assetPage([{ ...asset, environment: 'test' }])))
    .mockResolvedValueOnce(response({ ...cleanupPreview, ...overrides }));
  vi.stubGlobal('fetch', fetchMock);
  render(<ConfigProvider theme={{ token: { motion: false } }}><AssetsPage /></ConfigProvider>);
  await screen.findByText(asset.name);
  await moreAction(asset.name, `清理 ${asset.name} 测试数据`);
  const dialog = within(await screen.findByRole('dialog')); 
  await dialog.findByText('清理测试资产', { selector: 'strong' });
  return { dialog, fetchMock };
}

describe('AssetsPage', () => {
  beforeEach(() => {
    sessionStorage.setItem('sentinel-session-token', 'test-token');
    vi.stubGlobal('fetch', vi.fn()
      .mockResolvedValueOnce(response(assetPage([asset]))));
  });

  afterEach(() => { sessionStorage.clear(); vi.unstubAllGlobals(); });

  it('focuses the selected global-search asset and clears that focus when editing its search', async () => {
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = new URL(String(input), 'http://localhost');
      return Promise.resolve(response(assetPage(url.searchParams.has('asset_id')
        ? [asset] : [asset, { ...asset, id: 'asset-2', name: '另一台服务器' }])));
    });
    vi.stubGlobal('fetch', fetchMock);
    render(<ConfigProvider><AssetsPage initialAssetId="asset-1" initialQuery={asset.host} /></ConfigProvider>);
    await screen.findByText(asset.name);
    expect(screen.queryByText('另一台服务器')).not.toBeInTheDocument();
    expect(fetchMock.mock.calls[0][0]).toBe('/api/v1/assets?offset=0&limit=10&query=10.20.0.15&asset_id=asset-1');
    const search = screen.getByPlaceholderText('搜索名称、地址、分组或标签');
    expect(search).toHaveValue(asset.host);
    fireEvent.change(search, { target: { value: '' } });
    expect(await screen.findByText('另一台服务器')).toBeInTheDocument();
    await waitFor(() => expect(fetchMock.mock.calls[1][0]).toBe('/api/v1/assets?offset=0&limit=10'));
  });

  it('shows Linux assets and domestic distribution names', async () => {
    render(<ConfigProvider><AssetsPage /></ConfigProvider>);

    expect(await screen.findByText('openEuler 核心数据库')).toBeInTheDocument();
    expect(screen.getByText('openEuler')).toBeInTheDocument();
    expect(screen.getByText('openEuler · 生产 · 核心业务 · SSH 未配置')).toBeInTheDocument();
    expect(screen.getAllByText('待检查')).toHaveLength(2);
    expect(vi.mocked(fetch).mock.calls.map(([url]) => url)).toEqual(['/api/v1/assets?offset=0&limit=10']);
  });

  it('opens direct SSH login controls without a credential selector', async () => {
    render(<ConfigProvider><AssetsPage /></ConfigProvider>);
    await screen.findByText('openEuler 核心数据库');

    await userEvent.click(screen.getByRole('button', { name: '新建资产' }));

    const drawer = await screen.findByRole('dialog');
    expect(within(drawer).getByLabelText('资产名称')).toBeInTheDocument();
    expect(within(drawer).getByLabelText('主机地址')).toBeInTheDocument();
    expect(within(drawer).getByLabelText('操作系统')).toBeInTheDocument();
    expect(within(drawer).getByLabelText('SSH 用户名')).toBeInTheDocument();
    expect(within(drawer).getByText('SSH 认证方式', { selector: 'label' })).toBeInTheDocument();
    expect(within(drawer).queryByText('新增资产必填；编辑时留空保留原认证')).not.toBeInTheDocument();
    expect(within(drawer).getByText('密码', { selector: '.ant-select-selection-item' })).toBeInTheDocument();
    expect(within(drawer).getByLabelText('SSH 密码')).toBeInTheDocument();
    expect(within(drawer).queryByLabelText('连接凭据')).not.toBeInTheDocument();
  });

  it('submits inline SSH credentials with a new asset', async () => {
    const created = {
      ...asset,
      id: 'asset-2',
      name: 'new-node',
      host: '10.20.0.16',
      credential_id: 'credential-2',
      credential: { id: 'credential-2', name: '资产 SSH', username: 'root', credential_type: 'password' },
      status: 'online' as const,
      check_message: 'SSH 登录成功',
    };
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response(assetPage([asset])))
      .mockResolvedValueOnce(response(created, 201))
      .mockResolvedValueOnce(response(assetPage([created])));
    vi.stubGlobal('fetch', fetchMock);
    render(<ConfigProvider><AssetsPage /></ConfigProvider>);
    await screen.findByText(asset.name);
    await userEvent.click(screen.getByRole('button', { name: '新建资产' }));
    const drawer = await screen.findByRole('dialog');
    const fields = within(drawer);
    fireEvent.change(fields.getByLabelText('资产名称'), { target: { value: 'new-node' } });
    fireEvent.change(fields.getByLabelText('主机地址'), { target: { value: '10.20.0.16' } });
    fireEvent.change(fields.getByLabelText('SSH 用户名'), { target: { value: 'root' } });
    fireEvent.change(fields.getByLabelText('SSH 密码'), { target: { value: 'test-password' } });
    await userEvent.click(within(drawer).getByRole('button', { name: /保\s*存/ }));

    await waitFor(() => expect(fetchMock.mock.calls[1][0]).toBe('/api/v1/assets'));
    expect(await screen.findByText('资产已创建并完成 SSH 登录检查')).toBeInTheDocument();
    expect(JSON.parse(String(fetchMock.mock.calls[1][1]?.body))).toEqual(expect.objectContaining({
      name: 'new-node',
      host: '10.20.0.16',
      ssh_username: 'root',
      ssh_credential_type: 'password',
      ssh_secret: 'test-password',
      credential_id: null,
    }));
  }, 45_000);

  it('distinguishes legacy authentication and credential checks from network outages', async () => {
    const messages = ['SSH 登录认证失败：请检查用户名、密码或私钥', '未配置 SSH 凭据', 'SSH 凭据解密失败', 'SSH 网络连接失败'];
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(response(assetPage(messages.map((check_message, index) =>
      ({ ...asset, id: `asset-${index}`, status: 'offline', check_message }))))));
    render(<ConfigProvider><AssetsPage /></ConfigProvider>);
    await screen.findByText('认证失败');
    expect(screen.getByText('未配凭据')).toBeVisible();
    expect(screen.getByText('凭据异常')).toBeVisible();
    expect(screen.getByText('离线')).toBeVisible();
  });

  it.each([['unknown', 'SSH 认证失败'], ['unknown', '未配置凭据'], ['offline', '网络不可达']])(
    'does not toast success for a 200 check with %s and %s', async (status, check_message) => {
      const checked = { ...asset, status, check_message } as Asset;
      vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(response(assetPage([asset])))
        .mockResolvedValueOnce(response(checked))
        .mockResolvedValueOnce(response(assetPage([checked]))));
      render(<ConfigProvider><AssetsPage /></ConfigProvider>);
      await screen.findByText(asset.name);
      await moreAction(asset.name, `检查 ${asset.name}`);
      await waitFor(() => expect(document.querySelector('.ant-message-error, .ant-message-warning')).toHaveTextContent(check_message));
      expect(document.querySelector('.ant-message-success')).toBeNull();
    },
  );

  it('runs a read-only connectivity check and refreshes the row', async () => {
    const online = { ...asset, status: 'online', latency_ms: 9, check_message: 'SSH 端口可达' };
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response(assetPage([asset])))
      .mockResolvedValueOnce(response(online))
      .mockResolvedValueOnce(response(assetPage([online])));
    vi.stubGlobal('fetch', fetchMock);
    render(<ConfigProvider><AssetsPage /></ConfigProvider>);
    await screen.findByText('openEuler 核心数据库');

    await moreAction('openEuler 核心数据库', '检查 openEuler 核心数据库');

    await waitFor(() => expect(screen.getByText('在线')).toBeInTheDocument());
    expect(fetchMock.mock.calls[1][0]).toBe('/api/v1/assets/asset-1/check');
    expect(fetchMock.mock.calls[2][0]).toBe('/api/v1/assets?offset=0&limit=10');
  });

  it('does not expose a host key registration workflow', async () => {
    render(<ConfigProvider><AssetsPage /></ConfigProvider>);
    await screen.findByText('openEuler 核心数据库');
    expect(screen.queryByRole('button', { name: /登记 .*SSH (指纹|主机密钥)/ })).not.toBeInTheDocument();
    expect(screen.queryByText(/主机指纹/)).not.toBeInTheDocument();
  });

  it('opens current findings for the selected asset', async () => {
    const onViewFindings = vi.fn();
    render(<ConfigProvider><AssetsPage onViewFindings={onViewFindings} /></ConfigProvider>);
    await screen.findByText('openEuler 核心数据库');

    await moreAction('openEuler 核心数据库', '查看 openEuler 核心数据库 漏洞');

    expect(onViewFindings).toHaveBeenCalledWith('asset-1');
  });

  it('opens the terminal for an asset with a bound credential', async () => {
    const onOpenTerminal = vi.fn();
    vi.stubGlobal('fetch', vi.fn()
      .mockResolvedValueOnce(response(assetPage([{ ...asset, credential_id: 'credential-1' }]))));
    render(<ConfigProvider><AssetsPage onOpenTerminal={onOpenTerminal} /></ConfigProvider>);
    await screen.findByText('openEuler 核心数据库');
    await userEvent.click(screen.getByRole('button', { name: '打开 openEuler 核心数据库 终端' }));
    expect(onOpenTerminal).toHaveBeenCalledWith('asset-1');
  });

  it('archives an asset instead of physically deleting evidence', async () => {
    const archived = { ...asset, lifecycle_status: 'archived' as const, archived_at: '2026-09-08T08:00:00Z' };
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response(assetPage([asset])))
      .mockResolvedValueOnce(response(archived))
      .mockResolvedValueOnce(response(assetPage([], { metrics: { total: 0, online: 0, production: 0, unknown: 0 } })));
    vi.stubGlobal('fetch', fetchMock);
    render(<ConfigProvider><AssetsPage /></ConfigProvider>);
    await screen.findByText('openEuler 核心数据库');

    await moreAction('openEuler 核心数据库', '归档 openEuler 核心数据库');

    await waitFor(() => expect(fetchMock.mock.calls[1][0]).toBe('/api/v1/assets/asset-1/lifecycle'));
    await waitFor(() => expect(screen.queryByText('openEuler 核心数据库')).toBeNull());
  });

  it('requires dependency preview and exact confirmation for test cleanup', async () => {
    const testAsset = { ...asset, environment: 'test' as const };
    const preview = { asset_id: asset.id, allowed: true, reason: null,
      confirmation_phrase: 'DELETE asset-1', scan_tasks: 0, shared_scan_tasks: 0,
      vulnerability_findings: 0, vulnerability_cases: 0, reports: 0,
      monitoring_records: 0, terminal_sessions: 0, agent_recommendations: 0 };
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response(assetPage([testAsset])))
      .mockResolvedValueOnce(response(preview))
      .mockResolvedValueOnce(response({ status: 'deleted', audit_id: 'audit-1' }))
      .mockResolvedValueOnce(response(assetPage([], { metrics: { total: 0, online: 0, production: 0, unknown: 0 } })));
    vi.stubGlobal('fetch', fetchMock);
    render(<ConfigProvider><AssetsPage /></ConfigProvider>);
    await screen.findByText('openEuler 核心数据库');

    await moreAction('openEuler 核心数据库', '清理 openEuler 核心数据库 测试数据');
    const dialog = await screen.findByRole('dialog');
    const confirmButton = within(dialog).getByRole('button', { name: '确认清理' });
    expect(within(dialog).getByText('清理测试资产', { selector: 'strong' })).toBeInTheDocument();
    expect(within(dialog).getByText(asset.name)).toBeInTheDocument();
    expect(within(dialog).getByText(`${asset.host}:${asset.ssh_port}`)).toBeInTheDocument();
    expect(within(dialog).getByText('清理原因需 5 至 500 个字符，首尾空格不计入。')).toBeInTheDocument();
    await userEvent.type(within(dialog).getByLabelText('清理原因'), '清理自动化测试数据');
    await userEvent.type(within(dialog).getByLabelText('二次确认'), 'wrong');
    expect(confirmButton).toBeDisabled();
    await userEvent.clear(within(dialog).getByLabelText('二次确认'));
    await userEvent.type(within(dialog).getByLabelText('二次确认'), '  清理测试资产  ');
    expect(confirmButton).toBeEnabled();
    await userEvent.click(confirmButton);

    await waitFor(() => expect(fetchMock.mock.calls[2][0]).toBe('/api/v1/assets/asset-1/cleanup'));
    expect(fetchMock.mock.calls[2][1]).toEqual(expect.objectContaining({
      body: JSON.stringify({ reason: '清理自动化测试数据', confirmation: 'DELETE asset-1' }),
    }));
  }, 45_000);
  it('explains short cleanup reasons, exact Chinese confirmation and the maximum', async () => {
    const { dialog, fetchMock } = await showCleanup();
    const confirm = dialog.getByRole('button', { name: '确认清理' });
    fireEvent.change(dialog.getByLabelText('二次确认'), { target: { value: '清理测试资产' } });
    fireEvent.change(dialog.getByLabelText('清理原因'), { target: { value: '1' } });
    expect(confirm).toBeDisabled();
    expect(dialog.getByText('清理原因不足 5 个字符，请补充说明。')).toBeInTheDocument();
    expect(dialog.getByLabelText('清理原因')).toHaveAttribute('aria-invalid', 'true');
    fireEvent.change(dialog.getByLabelText('清理原因'), { target: { value: 'x'.repeat(501) } });
    expect(confirm).toBeDisabled();
    expect(dialog.getByText('清理原因不能超过 500 个字符。')).toBeInTheDocument();
    fireEvent.change(dialog.getByLabelText('清理原因'), { target: { value: '  清理测试记录  ' } });
    fireEvent.change(dialog.getByLabelText('二次确认'), { target: { value: 'DELETE asset-1' } });
    expect(confirm).toBeDisabled();
    expect(dialog.getByText('确认文本不匹配，请输入“清理测试资产”。')).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(2);
  }, 45_000);
  it.each([{ allowed: false }, { confirmation_phrase: '' }, { confirmation_phrase: 'DELETE other-asset' }, { asset_id: 'other-asset' }])(
    'does not confirm an invalid or rejected preview %j', async (overrides) => {
      const { dialog, fetchMock } = await showCleanup(overrides);
      fireEvent.change(dialog.getByLabelText('清理原因'), { target: { value: '清理测试记录' } });
      fireEvent.change(dialog.getByLabelText('二次确认'), { target: { value: '清理测试资产' } });
      const confirm = dialog.getByRole('button', { name: '确认清理' });
      expect(confirm).toBeDisabled(); fireEvent.click(confirm);
      expect(fetchMock).toHaveBeenCalledTimes(2);
    });
  it('clears the human confirmation when cleanup is cancelled and reopened', async () => {
    const { dialog, fetchMock } = await showCleanup();
    fireEvent.change(dialog.getByLabelText('清理原因'), { target: { value: '清理测试记录' } });
    fireEvent.change(dialog.getByLabelText('二次确认'), { target: { value: '清理测试资产' } });
    expect(dialog.getByRole('button', { name: '确认清理' })).toBeEnabled();
    fireEvent.click(dialog.getByRole('button', { name: /返\s*回/ }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    fetchMock.mockResolvedValueOnce(response(cleanupPreview));
    await moreAction(asset.name, `清理 ${asset.name} 测试数据`);
    const reopened = within(await screen.findByRole('dialog')); 
    expect(await reopened.findByLabelText('二次确认')).toHaveValue('');
    expect(reopened.getByLabelText('清理原因')).toHaveValue('');
    expect(reopened.getByRole('button', { name: '确认清理' })).toBeDisabled();
  });
  it('maps a human confirmation only once while cleanup is pending', async () => {
    const { dialog, fetchMock } = await showCleanup();
    let finish: (value: ReturnType<typeof response>) => void = () => { throw new Error('Missing request'); };
    fetchMock.mockReturnValueOnce(new Promise<ReturnType<typeof response>>((resolve) => { finish = resolve; }))
      .mockResolvedValueOnce(response(assetPage([], { metrics: { total: 0, online: 0, production: 0, unknown: 0 } })));
    fireEvent.change(dialog.getByLabelText('清理原因'), { target: { value: '  清理测试记录  ' } });
    fireEvent.change(dialog.getByLabelText('二次确认'), { target: { value: '  清理测试资产  ' } });
    const confirm = dialog.getByRole('button', { name: '确认清理' });
    fireEvent.click(confirm); fireEvent.click(confirm);
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(fetchMock.mock.calls[2][1]).toEqual(expect.objectContaining({
      body: JSON.stringify({ reason: '清理测试记录', confirmation: 'DELETE asset-1' }),
    }));
    await act(async () => { finish(response({ status: 'deleted', audit_id: 'audit-1' })); });
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  });
  it('ignores a late preview after switching cleanup targets', async () => {
    const other = { ...asset, id: 'asset-2', name: '另一测试服务器', environment: 'test' };
    let finish: (value: ReturnType<typeof response>) => void = () => { throw new Error('Missing preview'); };
    const fetchMock = vi.fn().mockResolvedValueOnce(response(assetPage([{ ...asset, environment: 'test' }, other])))
      .mockReturnValueOnce(new Promise<ReturnType<typeof response>>((resolve) => { finish = resolve; }))
      .mockResolvedValueOnce(response({ ...cleanupPreview, asset_id: other.id, confirmation_phrase: 'DELETE asset-2' }));
    vi.stubGlobal('fetch', fetchMock);
    render(<ConfigProvider theme={{ token: { motion: false } }}><AssetsPage /></ConfigProvider>);
    await moreAction(asset.name, `清理 ${asset.name} 测试数据`);
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: /返\s*回/ }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    await moreAction(other.name, `清理 ${other.name} 测试数据`);
    const dialog = within(await screen.findByRole('dialog'));
    await dialog.findByLabelText('清理原因');
    await act(async () => { finish(response(cleanupPreview)); });
    expect(dialog.getByText(other.name, { selector: 'strong' })).toBeInTheDocument();
    fireEvent.change(dialog.getByLabelText('清理原因'), { target: { value: '清理测试记录' } });
    fireEvent.change(dialog.getByLabelText('二次确认'), { target: { value: '清理测试资产' } });
    expect(dialog.getByRole('button', { name: '确认清理' })).toBeEnabled();
    expect(fetchMock).toHaveBeenCalledTimes(3);
  }, 45_000);

  it('presents only read-only actions to an auditor with assets:read', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(response(assetPage([{ ...asset, environment: 'test' }]))));
    render(<ConfigProvider><AssetsPage currentUser={{ role: 'auditor', permissions: ['assets:read'] }} onViewFindings={vi.fn()} /></ConfigProvider>);
    await screen.findByText(asset.name);
    expect(screen.getByText('只读')).toBeVisible();
    expect(screen.queryByRole('button', { name: '新建资产' })).toBeNull();
    expect(screen.queryByRole('button', { name: `编辑 ${asset.name}` })).toBeNull();
    expect(screen.queryByRole('button', { name: `打开 ${asset.name} 终端` })).toBeNull();
    expect(screen.getByPlaceholderText('搜索名称、地址、分组或标签')).toBeVisible();
    expect(screen.getAllByRole('combobox')).toHaveLength(3);
    expect(screen.getByRole('button', { name: '刷新' })).toBeVisible();
    expect(screen.getByRole('columnheader', { name: '操作' })).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: `更多操作 ${asset.name}` }));
    expect(await screen.findByRole('menuitem', { name: `查看 ${asset.name} 漏洞` })).toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: `检查 ${asset.name}` })).toBeNull();
    expect(screen.queryByRole('menuitem', { name: `停用 ${asset.name}` })).toBeNull();
    expect(screen.queryByRole('menuitem', { name: `归档 ${asset.name}` })).toBeNull();
    expect(screen.queryByRole('menuitem', { name: `清理 ${asset.name} 测试数据` })).toBeNull();
  });

  it('omits row actions whose callbacks are not passed for read-only access', async () => {
    render(<ConfigProvider><AssetsPage currentUser={{ role: 'auditor', permissions: ['assets:read'] }} /></ConfigProvider>);
    await screen.findByText(asset.name);
    expect(screen.queryByRole('button', { name: `打开 ${asset.name} 终端` })).toBeNull();
    expect(screen.queryByRole('button', { name: `更多操作 ${asset.name}` })).toBeNull();
    expect(screen.queryByRole('columnheader', { name: '操作' })).toBeNull();
  });

  it('keeps view filters working in read-only mode', async () => {
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = new URL(String(input), 'http://localhost');
      return Promise.resolve(response(assetPage(url.searchParams.has('query')
        ? [asset] : [asset, { ...asset, id: 'asset-2', name: '另一台服务器', host: '10.20.0.16' }])));
    });
    vi.stubGlobal('fetch', fetchMock);
    render(<ConfigProvider><AssetsPage currentUser={{ role: 'auditor', permissions: ['assets:read'] }} /></ConfigProvider>);
    await screen.findByText(asset.name);
    expect(screen.getByText('另一台服务器')).toBeVisible();
    fireEvent.change(screen.getByPlaceholderText('搜索名称、地址、分组或标签'), { target: { value: asset.host } });
    await waitFor(() => expect(screen.queryByText('另一台服务器')).toBeNull());
    expect(fetchMock.mock.calls[1][0]).toBe('/api/v1/assets?offset=0&limit=10&query=10.20.0.15');
    expect(screen.getByText(asset.name)).toBeVisible();
  });

  it('does not offer asset creation in the read-only empty state', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(response(assetPage([]))));
    render(<ConfigProvider><AssetsPage currentUser={{ role: 'auditor', permissions: ['assets:read'] }} /></ConfigProvider>);
    expect(await screen.findByText('暂无资产')).toBeVisible();
    expect(screen.getByText('只读')).toBeVisible();
    expect(screen.queryByRole('button', { name: '新建资产' })).toBeNull();
    expect(screen.queryByRole('columnheader', { name: '操作' })).toBeNull();
  });

  it('keeps creation, editing and row write actions for an operator with assets:write', async () => {
    render(<ConfigProvider><AssetsPage
      currentUser={{ role: 'operator', permissions: ['assets:read', 'assets:write', 'terminal:write'] }}
      onViewFindings={vi.fn()} onOpenTerminal={vi.fn()} /></ConfigProvider>);
    await screen.findByText(asset.name);
    expect(screen.getByRole('button', { name: '新建资产' })).toBeVisible();
    expect(screen.queryByText('只读')).toBeNull();
    expect(screen.getByRole('columnheader', { name: '操作' })).toBeVisible();
    expect(screen.getByRole('button', { name: `编辑 ${asset.name}` })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: `打开 ${asset.name} 终端` })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: `更多操作 ${asset.name}` }));
    expect(await screen.findByRole('menuitem', { name: `检查 ${asset.name}` })).toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: `停用 ${asset.name}` })).toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: `归档 ${asset.name}` })).toBeInTheDocument();
  });

  it('requests the paged endpoint and keeps server metrics accurate when filters match no rows', async () => {
    const metrics = { total: 12, online: 8, production: 5, unknown: 3 };
    const fetchMock = vi.fn().mockResolvedValue(response(assetPage([], { total: 0, metrics })));
    vi.stubGlobal('fetch', fetchMock);
    render(<ConfigProvider><AssetsPage /></ConfigProvider>);
    expect(await screen.findByText('暂无资产')).toBeVisible();
    expect(fetchMock.mock.calls.map(([url]) => url)).toEqual(['/api/v1/assets?offset=0&limit=10']);
    const band = document.querySelector('.metric-band')!;
    expect(band).toHaveTextContent('资产总数12');
    expect(band).toHaveTextContent('在线8');
    expect(band).toHaveTextContent('生产环境5');
    expect(band).toHaveTextContent('待检查3');
  });

  it('debounces keyword input and resets a filtered search to the first page', async () => {
    const records = Array.from({ length: 11 }, (_, index) => ({
      ...asset, id: `asset-${index}`, name: `入口 ${index}`, host: `10.20.0.${index + 1}`,
    }));
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = new URL(String(input), 'http://localhost');
      const offset = Number(url.searchParams.get('offset') ?? '0');
      return Promise.resolve(response(assetPage(
        offset === 0 ? records.slice(0, 10) : records.slice(10), { total: records.length },
      )));
    });
    vi.stubGlobal('fetch', fetchMock);
    render(<ConfigProvider><AssetsPage /></ConfigProvider>);
    await screen.findByText('入口 0');
    fireEvent.click(screen.getByTitle('2'));
    await screen.findByText('入口 10');
    expect(fetchMock.mock.calls[1][0]).toBe('/api/v1/assets?offset=10&limit=10');

    const search = screen.getByPlaceholderText('搜索名称、地址、分组或标签');
    fireEvent.change(search, { target: { value: '入' } });
    fireEvent.change(search, { target: { value: '入口' } });
    fireEvent.change(search, { target: { value: '入口 2' } });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(3));
    const url = new URL(String(fetchMock.mock.calls[2][0]), 'http://localhost');
    expect(url.pathname).toBe('/api/v1/assets');
    expect(url.searchParams.get('offset')).toBe('0');
    expect(url.searchParams.get('limit')).toBe('10');
    expect(url.searchParams.get('query')).toBe('入口 2');
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it('sends only active filters, omits defaults and returns to the first page when a filter changes', async () => {
    const records = Array.from({ length: 11 }, (_, index) => ({
      ...asset, id: `asset-${index}`, name: `入口 ${index}`, host: `10.20.0.${index + 1}`,
    }));
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = new URL(String(input), 'http://localhost');
      const offset = Number(url.searchParams.get('offset') ?? '0');
      return Promise.resolve(response(assetPage(
        offset === 0 ? records.slice(0, 10) : records.slice(10), { total: records.length },
      )));
    });
    vi.stubGlobal('fetch', fetchMock);
    render(<ConfigProvider><AssetsPage /></ConfigProvider>);
    await screen.findByText('入口 0');
    fireEvent.click(screen.getByTitle('2'));
    await screen.findByText('入口 10');
    expect(fetchMock.mock.calls[1][0]).toBe('/api/v1/assets?offset=10&limit=10');

    fireEvent.mouseDown(screen.getByRole('combobox', { name: '资产生命周期' }));
    fireEvent.click(await screen.findByText('仅停用', { selector: '.ant-select-item-option-content' }));
    await waitFor(() => expect(fetchMock.mock.calls[2][0]).toBe('/api/v1/assets?offset=0&limit=10&lifecycle=disabled'));
    fireEvent.mouseDown(screen.getByRole('combobox', { name: '资产状态' }));
    fireEvent.click(await screen.findByText('在线', { selector: '.ant-select-item-option-content' }));
    await waitFor(() => expect(fetchMock.mock.calls[3][0])
      .toBe('/api/v1/assets?offset=0&limit=10&lifecycle=disabled&status=online'));
    fireEvent.mouseDown(screen.getByRole('combobox', { name: '资产系统' }));
    fireEvent.click(await screen.findByText('Ubuntu', { selector: '.ant-select-item-option-content' }));
    await waitFor(() => expect(fetchMock.mock.calls[4][0])
      .toBe('/api/v1/assets?offset=0&limit=10&lifecycle=disabled&status=online&os_family=ubuntu'));
  });

  it('keeps the previous page after a pagination failure and retries only the requested page', async () => {
    const records = Array.from({ length: 11 }, (_, index) => ({
      ...asset, id: `asset-${index}`, name: `入口 ${index}`, host: `10.20.0.${index + 1}`,
    }));
    let failPageTwo = true;
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = new URL(String(input), 'http://localhost');
      const offset = Number(url.searchParams.get('offset') ?? '0');
      if (offset === 10) {
        if (failPageTwo) {
          failPageTwo = false;
          return Promise.reject(new Error('第 2 页暂不可用'));
        }
        return Promise.resolve(response(assetPage(records.slice(10), { total: records.length })));
      }
      return Promise.resolve(response(assetPage(records.slice(0, 10), { total: records.length })));
    });
    vi.stubGlobal('fetch', fetchMock);
    render(<ConfigProvider><AssetsPage /></ConfigProvider>);
    await screen.findByText('入口 0');
    fireEvent.click(screen.getByTitle('2'));
    expect(await screen.findByText('资产列表第 2 页读取失败，仍显示第 1 页')).toBeVisible();
    expect(screen.getByText('入口 0')).toBeVisible();
    expect(fetchMock.mock.calls[1][0]).toBe('/api/v1/assets?offset=10&limit=10');
    fireEvent.click(screen.getByText(/^重\s*试$/));
    expect(await screen.findByText('入口 10')).toBeVisible();
    expect(fetchMock.mock.calls[2][0]).toBe('/api/v1/assets?offset=10&limit=10');
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it('drops retained rows, pagination and metrics when list access is lost', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response(assetPage([asset])))
      .mockResolvedValueOnce(response({ detail: '无权读取资产' }, 403));
    vi.stubGlobal('fetch', fetchMock);
    render(<ConfigProvider><AssetsPage /></ConfigProvider>);
    await screen.findByText(asset.name);
    fireEvent.click(screen.getByRole('button', { name: '刷新' }));
    expect(await screen.findByText('无权读取此数据')).toBeVisible();
    expect(screen.queryByText(asset.name)).toBeNull();
    expect(document.querySelector('.ant-pagination')).toBeNull();
    expect(document.querySelector('.metric-band')).toHaveTextContent('资产总数—');
  });

  it('corrects an out-of-range page to the last valid page without leaving stale rows', async () => {
    const records = Array.from({ length: 11 }, (_, index) => ({
      ...asset, id: `asset-${index}`, name: `入口 ${index}`, host: `10.20.0.${index + 1}`,
    }));
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = new URL(String(input), 'http://localhost');
      const offset = Number(url.searchParams.get('offset') ?? '0');
      if (offset === 10) return Promise.resolve(response(assetPage([], { total: 10 })));
      return Promise.resolve(response(assetPage(records.slice(0, 10), { total: records.length })));
    });
    vi.stubGlobal('fetch', fetchMock);
    render(<ConfigProvider><AssetsPage /></ConfigProvider>);
    await screen.findByText('入口 0');
    fireEvent.click(screen.getByTitle('2'));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    expect(await screen.findByText('入口 0')).toBeVisible();
    expect(screen.queryByText('暂无资产')).toBeNull();
    expect(document.querySelector('.ant-pagination-item-active')).toHaveTextContent('1');
  });
});
