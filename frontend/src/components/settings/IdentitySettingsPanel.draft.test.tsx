import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { ConfigProvider } from 'antd';
import { beforeEach, expect, it, vi } from 'vitest';
import { getIdentitySource, saveIdentitySource, testIdentitySource, type IdentitySource, type IdentityTest } from '../../api/identitySources';
import { invalidateResources } from '../../hooks/resourceStore';
import { IdentitySettingsPanel } from './IdentitySettingsPanel';

vi.mock('../../api/identitySources', () => ({
  getIdentitySource: vi.fn(), saveIdentitySource: vi.fn(), testIdentitySource: vi.fn(),
}));

const oidc = {
  issuer_url: 'https://issuer.example', client_id: 'reader', redirect_uri: 'https://app.example/callback',
  scopes: ['openid', 'profile'], timeout_seconds: 10, secret_configured: false, revision: 'one',
  tested_at: null, test_success: false, verified_admin_login: false, updated_at: null,
};
const result = { success: true, message: '当前草稿测试通过', latency_ms: 20, checked_at: '2026-12-31T00:00:00Z' };
const ui = <ConfigProvider theme={{ token: { motion: false } }}><IdentitySettingsPanel provider="oidc" /></ConfigProvider>;
const button = (name: string | RegExp) => screen.getByRole('button', { name });
const edit = async () => {
  const field = await screen.findByDisplayValue('reader', {}, { timeout: 5000 });
  fireEvent.change(field, { target: { value: 'draft-id' } });
  return field;
};
const refresh = () => act(async () => invalidateResources(['system']));
beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(getIdentitySource).mockResolvedValue(oidc);
  vi.mocked(testIdentitySource).mockResolvedValue(result);
});

it('刷新时继续编辑，临时失败禁止测试和保存，成功重试后草稿不丢失', async () => {
  render(ui);
  const field = await edit();
  let fail!: (reason: Error) => void;
  vi.mocked(getIdentitySource).mockReturnValueOnce(new Promise<IdentitySource>((_, reject) => { fail = reject; }));
  await refresh();
  expect(field).toBeEnabled();
  expect(button('保存连接')).toBeDisabled();
  fireEvent.change(field, { target: { value: 'draft-continued' } });
  await act(async () => fail(new Error('刷新不可用')));
  expect(field).toHaveValue('draft-continued');
  expect(button('测试当前配置')).toBeDisabled();
  fireEvent.click(button('保存连接'));
  fireEvent.click(button('测试当前配置'));
  expect(saveIdentitySource).not.toHaveBeenCalled();
  expect(testIdentitySource).not.toHaveBeenCalled();
  fireEvent.click(button(/重\s*试/));
  await waitFor(() => expect(button('保存连接')).toBeEnabled());
  expect(field).toHaveValue('draft-continued');
});

it('修改草稿清掉旧测试提示，冲突时禁止写入，放弃后清理替换值并载入新数据', async () => {
  render(ui);
  const field = await edit();
  fireEvent.click(button('测试当前配置'));
  await screen.findByText(result.message);
  fireEvent.change(screen.getByLabelText('Client Secret'), { target: { value: 'synthetic-only' } });
  expect(screen.queryByText(result.message)).toBeNull();
  vi.mocked(getIdentitySource).mockResolvedValueOnce({ ...oidc, client_id: 'new-id', revision: 'two' });
  await refresh();
  expect(field).toHaveValue('draft-id');
  expect(button('保存连接')).toBeDisabled();
  expect(button('测试当前配置')).toBeDisabled();
  fireEvent.click(button('放弃草稿并载入'));
  expect(await screen.findByDisplayValue('new-id')).toBeVisible();
  expect(screen.getByLabelText('Client Secret')).toHaveValue('');
  expect(screen.queryByText(result.message)).toBeNull();
  expect(saveIdentitySource).not.toHaveBeenCalled();
});

it('撤权时移除草稿，迟到的测试结果不能在重新授权后出现', async () => {
  let finish!: (value: IdentityTest) => void;
  vi.mocked(testIdentitySource).mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
  render(ui);
  await edit();
  fireEvent.click(button('测试当前配置'));
  await waitFor(() => expect(testIdentitySource).toHaveBeenCalledTimes(1));
  vi.mocked(getIdentitySource).mockRejectedValueOnce(Object.assign(new Error('已撤权'), { status: 403 }));
  await refresh();
  expect(screen.queryByDisplayValue('draft-id')).toBeNull();
  await act(async () => finish(result));
  fireEvent.click(button(/重\s*试/));
  await screen.findByDisplayValue('reader');
  expect(screen.queryByText(result.message)).toBeNull();
  expect(button('测试当前配置')).toBeEnabled();
});

it('测试按钮本地校验期间离开，校验完成后不再发请求', async () => {
  const view = render(ui);
  await edit();
  fireEvent.click(button('测试当前配置'));
  view.unmount();
  await act(async () => { await Promise.resolve(); });
  expect(testIdentitySource).not.toHaveBeenCalled();
  expect(saveIdentitySource).not.toHaveBeenCalled();
});

it.each(['保存连接', '测试当前配置'])('%s直接返回无权时立即移除草稿和旧结果', async action => {
  const forbidden = Object.assign(new Error('当前权限已收回'), { status: 403 });
  vi.mocked(testIdentitySource).mockRejectedValueOnce(forbidden);
  vi.mocked(saveIdentitySource).mockRejectedValueOnce(forbidden);
  render(ui);
  await edit();
  fireEvent.change(screen.getByLabelText('Client Secret'), { target: { value: 'temporary-input' } });
  fireEvent.click(button(action));
  await screen.findByText('当前权限已收回');
  expect(screen.queryByLabelText('Client Secret')).toBeNull();
  expect(screen.queryByDisplayValue('draft-id')).toBeNull();
  fireEvent.click(button(/重\s*试/));
  await screen.findByDisplayValue('reader');
  expect(screen.getByLabelText('Client Secret')).toHaveValue('');
  expect(screen.queryByText('当前权限已收回')).toBeNull();
});
