import { act, fireEvent, render, screen } from '@testing-library/react';
import { ConfigProvider } from 'antd';
import type { ReactNode } from 'react';
import { afterEach, expect, it, vi } from 'vitest';
import App from './App';
import { auditor } from './pages/SystemPage.test-helpers';

vi.mock('./components/AppShell', () => ({
  AppShell: ({ children }: { children: ReactNode }) => <section aria-label="工作区">{children}</section>,
}));
vi.mock('./components/AccessGate', () => ({ AccessGate: () => <p>登录入口</p> }));

afterEach(() => {
  window.history.replaceState({}, '', '/');
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it('isolates personal MFA recovery codes from revoked-session polling until acknowledged', async () => {
  window.history.replaceState({}, '', '/?page=user-security');
  const interval = vi.spyOn(window, 'setInterval');
  let revoked = false;
  const requests = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (revoked) return { ok: false, status: 401, json: async () => ({}) };
    if (url.endsWith('/auth/me')) return { ok: true, json: async () => auditor };
    if (url.endsWith('/confirm')) {
      revoked = true;
      return { ok: true, json: async () => ({ enabled: true, recovery_codes: ['RECOVERY-ONCE'] }) };
    }
    return { ok: true, json: async () => ({ enabled: false, secret: 'test', otpauth_uri: 'otpauth://totp/test' }) };
  });
  vi.stubGlobal('fetch', requests);
  render(<ConfigProvider theme={{ token: { motion: false } }}><App /></ConfigProvider>);
  fireEvent.click(await screen.findByText('启用 MFA'));
  fireEvent.change(await screen.findByLabelText('验证器验证码'), { target: { value: '123456' } });
  fireEvent.click(screen.getByText('确认启用'));
  await screen.findByText('RECOVERY-ONCE');
  const poll = interval.mock.calls.find(([, ms]) => ms === 30_000)?.[0];
  expect(poll).toBeTypeOf('function');
  await act(async () => {
    window.dispatchEvent(new Event('focus'));
    if (typeof poll === 'function') poll();
    window.dispatchEvent(new Event('sentinel:session-expired'));
  });
  expect(requests).toHaveBeenCalledTimes(4);
  expect(screen.queryByLabelText('工作区')).toBeNull();
  expect(screen.getByText('RECOVERY-ONCE')).toBeInTheDocument();
  expect(JSON.stringify([sessionStorage, localStorage])).not.toContain('RECOVERY-ONCE');
  fireEvent.click(screen.getByText('保存恢复码并重新登录'));
  expect(screen.getByText('登录入口')).toBeInTheDocument();
  expect(screen.queryByText('RECOVERY-ONCE')).toBeNull();
});
