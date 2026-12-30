import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { ConfigProvider } from 'antd';
import { afterEach, expect, it, vi } from 'vitest';
import { SystemPage } from './SystemPage';
import { asset, auditor, systemStatus } from './SystemPage.test-helpers';

afterEach(() => vi.unstubAllGlobals());

const admin = { ...auditor, id: 'admin', role: 'admin' as const, username: 'admin' };
const users = ['alpha', 'beta'].map(id => ({ ...auditor, id, username: id, access_revision: 1 }));
const ok = (data: unknown) => ({ ok: true, json: async () => data });
const access = (id: string) => ({ user_id: id, revision: 1, asset_scope: 'assigned',
  entries: id === 'alpha' ? [{ asset_id: asset.id, can_ssh: false }] : [] });
const setup = (id: string) => ({ enabled: false, secret: `setup-${id}`, otpauth_uri: `otpauth://totp/${id}` });

function renderPending(path: string) {
  let finish!: (result: unknown) => void;
  const delayed = new Promise(resolve => { finish = resolve; });
  const requests = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.endsWith(`/alpha/${path}`)) return delayed;
    if (url.endsWith('/asset-access')) return ok(access('beta'));
    if (url.endsWith('/mfa/setup')) return ok(setup(url.includes('/alpha/') ? 'alpha' : 'beta'));
    if (url.endsWith('/auth/users')) return ok(users);
    return ok(url.endsWith('/assets') ? [asset] : systemStatus);
  });
  vi.stubGlobal('fetch', requests);
  render(<ConfigProvider theme={{ token: { motion: false } }}><SystemPage currentUser={admin} /></ConfigProvider>);
  return { finish, requests };
}

async function closeDialog() {
  const dialog = await screen.findByRole('dialog');
  fireEvent.click(within(dialog).getByRole('button', { name: 'Close' }));
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
}

it.each([true, false])('ignores a late asset permission read after switching equal revisions (success: %s)', async success => {
  const { finish } = renderPending('asset-access');
  const buttons = await screen.findAllByRole('button', { name: '资产授权' });
  fireEvent.click(buttons[0]);
  await closeDialog();
  fireEvent.click(buttons[1]);
  await waitFor(() => expect(screen.getByText('保存资产授权').closest('button')).toBeEnabled());
  await act(async () => finish(success ? ok(access('alpha')) : { ok: false, status: 503, json: async () => ({ detail: 'late failure' }) }));
  expect(screen.getByText('资产授权：beta')).toBeInTheDocument();
  expect(screen.getByLabelText('核心服务器查看权限')).not.toBeChecked();
  expect(screen.queryByText('late failure')).toBeNull();
});

it('uses personal MFA for the administrator without reloading users after session revocation', async () => {
  const onRecoveryCodes = vi.fn();
  const requests = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.endsWith('/mfa/setup')) return ok(setup('admin'));
    if (url.endsWith('/mfa/confirm')) return ok({ enabled: true, recovery_codes: ['code-admin'] });
    if (url.endsWith('/auth/users')) return ok([admin]);
    return ok(url.endsWith('/assets') ? [] : systemStatus);
  });
  vi.stubGlobal('fetch', requests);
  render(<ConfigProvider theme={{ token: { motion: false } }}>
    <SystemPage currentUser={admin} onRecoveryCodes={onRecoveryCodes} />
  </ConfigProvider>);
  fireEvent.click(await screen.findByLabelText('设置 admin MFA'));
  fireEvent.change(await screen.findByLabelText('验证器验证码'), { target: { value: '123456' } });
  fireEvent.click(screen.getByText('确认启用'));
  await waitFor(() => expect(onRecoveryCodes).toHaveBeenCalledWith(['code-admin']));
  const paths = requests.mock.calls.map(([url]) => String(url));
  expect(paths).toContain('/api/v1/auth/me/mfa/confirm');
  expect(paths.slice(paths.indexOf('/api/v1/auth/me/mfa/confirm') + 1)).not.toContain('/api/v1/auth/users');
});

it.each(['mfa/setup', 'mfa/confirm'])('discards a stale %s response after reopening for another user', async path => {
  const { finish, requests } = renderPending(path);
  fireEvent.click(await screen.findByLabelText('设置 alpha MFA'));
  if (path === 'mfa/confirm') {
    fireEvent.change(await screen.findByLabelText('验证器验证码'), { target: { value: '123456' } });
    fireEvent.click(screen.getByText('确认启用'));
    await waitFor(() => expect(requests.mock.calls.some(([url]) => String(url).endsWith(path))).toBe(true));
  }
  await closeDialog();
  fireEvent.click(screen.getByLabelText('设置 beta MFA'));
  await screen.findByText('setup-beta');
  await act(async () => finish(ok(path === 'mfa/setup' ? setup('alpha') : { enabled: true, recovery_codes: ['code-alpha'] })));
  expect(screen.getByText('setup-beta')).toBeInTheDocument();
  expect(screen.queryByText('setup-alpha')).toBeNull();
  expect(screen.queryByText('code-alpha')).toBeNull();
});
