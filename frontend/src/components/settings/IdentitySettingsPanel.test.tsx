import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { ConfigProvider } from 'antd';
import { beforeEach, expect, it, vi } from 'vitest';
import { IdentitySettingsPanel } from './IdentitySettingsPanel';
import { getIdentitySource, saveIdentitySource, testIdentitySource } from '../../api/identitySources';
import { invalidateResources } from '../../hooks/resourceStore';
vi.mock('../../api/identitySources', () => ({
  getIdentitySource: vi.fn(), saveIdentitySource: vi.fn(), testIdentitySource: vi.fn(),
}));
const ldap = {
  server_url: 'ldaps://directory.example:636', base_dn: 'dc=example', bind_dn: 'cn=reader,dc=example',
  user_filter: '(uid={username})', username_attribute: 'uid', subject_attribute: 'entryUUID',
  display_name_attribute: 'displayName', timeout_seconds: 10, secret_configured: true,
  tested_at: null, test_success: false, verified_admin_login: false, updated_at: null,
};
beforeEach(() => { vi.clearAllMocks(); vi.mocked(getIdentitySource).mockResolvedValue(ldap); });
const mount = () => render(<ConfigProvider theme={{ token: { motion: false } }}><IdentitySettingsPanel provider="ldap" /></ConfigProvider>);
it('does not infer secret status before the read completes, retries and preserves the edited revision', async () => {
  vi.mocked(getIdentitySource).mockRejectedValueOnce(new Error('身份源超时')).mockResolvedValueOnce({ ...ldap, revision: 'a' });
  mount();
  expect(screen.queryByText('密钥未配置')).not.toBeInTheDocument();
  expect(screen.queryByLabelText('LDAP 地址')).not.toBeInTheDocument();
  await screen.findByText('身份源超时');
  fireEvent.click(screen.getByRole('button', { name: /重\s*试/ }));
  const field = await screen.findByDisplayValue(ldap.server_url);
  fireEvent.change(field, { target: { value: 'ldaps://draft.example' } });
  vi.mocked(getIdentitySource).mockResolvedValueOnce({ ...ldap, server_url: 'ldaps://changed.example', revision: 'b' });
  await act(async () => invalidateResources(['system']));
  expect(getIdentitySource).toHaveBeenCalledTimes(3);
  expect(field).toHaveValue('ldaps://draft.example');
  expect(screen.getByRole('button', { name: '保存连接' })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: '保存连接' }));
  expect(saveIdentitySource).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: '放弃草稿并载入' }));
  const reloaded = await screen.findByDisplayValue('ldaps://changed.example');
  fireEvent.change(reloaded, { target: { value: 'ldaps://approved.example' } });
  vi.mocked(saveIdentitySource).mockResolvedValueOnce({ ...ldap, server_url: 'ldaps://approved.example', revision: 'c' });
  fireEvent.click(screen.getByRole('button', { name: '保存连接' }));
  await screen.findByText('身份源连接已保存');
  expect(saveIdentitySource).toHaveBeenCalledWith('ldap', expect.objectContaining({ server_url: 'ldaps://approved.example' }), 'b');
  vi.mocked(getIdentitySource).mockRejectedValueOnce(Object.assign(new Error('权限已失效'), { status: 403 }));
  await act(async () => invalidateResources(['system']));
  expect(screen.queryByLabelText('LDAP 地址')).not.toBeInTheDocument();
});
it('tests current unsaved connection values and displays real failure without saving', async () => {
  mount();
  const url = await screen.findByLabelText('LDAP 地址');
  await waitFor(() => expect(url).toHaveValue(ldap.server_url));
  fireEvent.change(url, { target: { value: 'ldaps://new-directory.example:636' } });
  vi.mocked(testIdentitySource).mockResolvedValue({ success: false, message: 'TLS 证书验证失败', checked_at: '2026-11-17T00:00:00Z', latency_ms: 123 });
  fireEvent.click(screen.getByRole('button', { name: '测试当前配置' }));
  expect(await screen.findByText('TLS 证书验证失败')).toBeInTheDocument();
  expect(testIdentitySource).toHaveBeenCalledWith('ldap', expect.objectContaining({ server_url: 'ldaps://new-directory.example:636' }));
  expect(saveIdentitySource).not.toHaveBeenCalled();
  expect(screen.getByLabelText('绑定密码')).toHaveValue('');
});
it('preserves replacement secret after a failed save', async () => {
  mount(); await waitFor(() => expect(screen.getByLabelText('LDAP 地址')).toHaveValue(ldap.server_url));
  fireEvent.change(screen.getByLabelText('绑定密码'), { target: { value: 'pending-secret' } });
  vi.mocked(saveIdentitySource).mockRejectedValue(new Error('身份源保存失败'));
  fireEvent.click(screen.getByRole('button', { name: '保存连接' }));
  expect(await screen.findByText('身份源保存失败')).toBeInTheDocument();
  expect(screen.getByLabelText('绑定密码')).toHaveValue('pending-secret');
});
