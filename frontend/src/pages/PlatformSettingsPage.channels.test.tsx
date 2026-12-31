import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { ConfigProvider } from 'antd';
import { beforeEach, expect, it, vi } from 'vitest';
import { getPlatformSettings, type PlatformSettingsResponse } from '../api/system';
import { getAlertNotificationConfig, type AlertNotificationConfig } from '../api/alertNotifications';
import { getWebhookChannel } from '../api/settingsNotifications';
import { PlatformSettingsPage } from './PlatformSettingsPage';

vi.mock('../api/system', () => ({ getPlatformSettings: vi.fn() }));
vi.mock('../api/alertNotifications', () => ({ getAlertNotificationConfig: vi.fn() }));
vi.mock('../api/settingsNotifications', () => ({ getWebhookChannel: vi.fn() }));
vi.mock('../components/AuthPolicyPanel', () => ({ AuthPolicyPanel: () => null }));
vi.mock('../components/AISettingsPanel', () => ({ AISettingsPanel: () => null }));
vi.mock('../components/settings/StorageSettingsPanel', () => ({ StorageSettingsPanel: () => null }));

const original: AlertNotificationConfig = {
  enabled: true, configured: true, host: 'mail.example.test', port: 465, security: 'ssl', username: '',
  sender: '', recipients: [], password_configured: false, updated_at: null, revision: 'initial',
};
const page = (onBack: () => void) => <ConfigProvider theme={{ token: { motion: false } }}>
  <PlatformSettingsPage initialCategory="notifications" onBack={onBack}
    currentUser={{ id: 'operator', username: 'operator', role: 'admin', display_name: null, enabled: true,
      created_at: '', last_login_at: null, must_change_password: false }} />
</ConfigProvider>;
const click = (name: string) => fireEvent.click(screen.getByRole('button', { name }));
const channel = () => fireEvent.click(screen.getByRole('tab', { name: '消息渠道' }));
beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(getPlatformSettings).mockResolvedValue({ settings: {} } as PlatformSettingsResponse);
  vi.mocked(getAlertNotificationConfig).mockResolvedValue(original);
  vi.mocked(getWebhookChannel).mockResolvedValue({ enabled: false, token_configured: false, url_masked: null, updated_at: null, revision: 'initial' });
});

it('refreshes the active settings tab and never reads an inactive channel', async () => {
  render(page(vi.fn()));
  const input = await screen.findByDisplayValue(original.host);
  vi.mocked(getAlertNotificationConfig).mockResolvedValue({ ...original, host: 'new.example.test', revision: 'changed' });
  click('刷新系统设置');
  expect(getAlertNotificationConfig).toHaveBeenCalledTimes(2);
  await waitFor(() => expect(input).toHaveValue('new.example.test'));
  expect(getWebhookChannel).not.toHaveBeenCalled();
  channel();
  await screen.findByLabelText('Webhook 地址');
  click('刷新系统设置');
  expect(getWebhookChannel).toHaveBeenCalledTimes(2);
  expect(getAlertNotificationConfig).toHaveBeenCalledTimes(2);
}, 30000);

it('keeps edits when cancelling navigation and clears them when discarding a separate channel', async () => {
  const back = vi.fn();
  render(page(back));
  const input = await screen.findByDisplayValue(original.host);
  fireEvent.change(input, { target: { value: 'draft.example.test' } });
  channel();
  expect(getWebhookChannel).not.toHaveBeenCalled();
  click('继续编辑');
  expect(input).toHaveValue('draft.example.test');
  fireEvent.click(screen.getByRole('tab', { name: '投递规则' }));
  click('继续编辑');
  click('返回工作台');
  expect(back).not.toHaveBeenCalled();
  click('继续编辑');
  channel();
  click('放弃草稿并离开');
  await screen.findByLabelText('Webhook 地址');
  fireEvent.click(screen.getByRole('tab', { name: '邮件' }));
  expect(await screen.findByDisplayValue(original.host)).toBeVisible();
  expect(screen.queryByDisplayValue('draft.example.test')).toBeNull();
  click('返回工作台');
  expect(back).toHaveBeenCalledTimes(1);
}, 30000);

it('clears an open leave confirmation on revocation of the active channel', async () => {
  render(page(vi.fn()));
  const input = await screen.findByDisplayValue(original.host);
  fireEvent.change(input, { target: { value: 'draft.example.test' } });
  let deny!: (error: Error) => void;
  vi.mocked(getAlertNotificationConfig).mockReturnValueOnce(new Promise((_, reject) => { deny = reject; }));
  click('刷新系统设置');
  click('返回工作台');
  await waitFor(() => expect(screen.getByRole('dialog')).toBeVisible());
  await act(async () => deny(Object.assign(new Error('权限已撤回'), { status: 403 })));
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  expect(screen.queryByDisplayValue('draft.example.test')).toBeNull();
}, 30000);
