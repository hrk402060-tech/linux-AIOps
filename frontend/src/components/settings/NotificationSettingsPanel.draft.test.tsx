import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { ConfigProvider } from 'antd';
import { beforeEach, expect, it, vi } from 'vitest';
import { getAlertNotificationConfig, saveAlertNotificationConfig } from '../../api/alertNotifications';
import { getWebhookChannel, saveWebhookChannel, testSettingsChannel, type SettingsConnectionTest } from '../../api/settingsNotifications';
import { invalidateResources } from '../../hooks/resourceStore';
import { NotificationSettingsPanel } from './NotificationSettingsPanel';

vi.mock('../../api/alertNotifications', () => ({
  getAlertNotificationConfig: vi.fn(), saveAlertNotificationConfig: vi.fn(),
}));
vi.mock('../../api/settingsNotifications', () => ({
  getWebhookChannel: vi.fn(), saveWebhookChannel: vi.fn(), testSettingsChannel: vi.fn(),
}));

const stamp = '2026-12-31T01:00:00Z';
const nextStamp = '2026-12-31T01:01:00Z';
const smtp = {
  configured: true, enabled: true, host: 'one.example.test', port: 587, security: 'starttls' as const,
  username: '', sender: 'notify@example.test', recipients: ['admin@example.test'],
  password_configured: true, updated_at: stamp, revision: 'first',
};
const webhook = { enabled: true, url_masked: 'https://one.example.test/***', token_configured: true, updated_at: stamp, revision: 'first' };
const changed = { ...webhook, url_masked: 'https://two.example.test/***', updated_at: nextStamp, revision: 'second' };
const tested = { ok: true, detail: '前一版本的测试回执', checked_at: stamp };
type Channel = 'email' | 'webhook';
const invalidate = (channel: Channel) => act(() => invalidateResources([channel === 'email' ? 'alert-notification-config' : 'system']));
const button = (text: string) => screen.getByText(text).closest('button')!;
const save = (channel: Channel) => button(channel === 'email' ? '保存通知配置' : '保存消息渠道');
const test = (channel: Channel) => button(channel === 'email' ? '发送测试邮件' : '测试已保存渠道');
function expectNoWrites() {
  expect(saveWebhookChannel).not.toHaveBeenCalled();
  expect(saveAlertNotificationConfig).not.toHaveBeenCalled();
  expect(testSettingsChannel).not.toHaveBeenCalled();
}
async function edit(channel: Channel) {
  render(<ConfigProvider theme={{ token: { motion: false } }}>
    <NotificationSettingsPanel channel={channel} />
  </ConfigProvider>);
  const input = await screen.findByLabelText(channel === 'email' ? 'SMTP 服务器' : 'Webhook 地址', {}, { timeout: 5000 });
  const text = channel === 'email' ? 'draft.example.test' : 'https://draft.example.test/alerts';
  const replacement = channel === 'email' ? 'SMTP 密码' : '认证密钥';
  fireEvent.change(input, { target: { value: text } });
  fireEvent.change(screen.getByLabelText(replacement), { target: { value: 'synthetic-only' } });
  return { input, text, replacement };
}
beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(getAlertNotificationConfig).mockResolvedValue(smtp);
  vi.mocked(getWebhookChannel).mockResolvedValue(webhook);
  vi.mocked(testSettingsChannel).mockResolvedValue(tested);
});

it.each(['email', 'webhook'] as const)('retains %s edits and blocks save and test while the latest read fails', async channel => {
  const { input, text, replacement } = await edit(channel);
  const error = new Error('刷新配置失败');
  if (channel === 'email') vi.mocked(getAlertNotificationConfig).mockRejectedValueOnce(error);
  else vi.mocked(getWebhookChannel).mockRejectedValueOnce(error);
  invalidate(channel);
  await screen.findByText(error.message, {}, { timeout: 5000 });
  expect(input).toHaveValue(text);
  expect(screen.getByLabelText(replacement)).toHaveValue('synthetic-only');
  expect(save(channel)).toBeDisabled();
  expect(test(channel)).toBeDisabled();
  await act(async () => fireEvent.submit(input.closest('form')!));
  expectNoWrites();
  fireEvent.click(screen.getByRole('button', { name: /重\s*试/ }));
  await waitFor(() => expect(save(channel)).toBeEnabled(), { timeout: 5000 });
  expect(input).toHaveValue(text);
  expectNoWrites();
}, 25000);

it.each(['email', 'webhook'] as const)('prevents a %s draft from overwriting a changed version and discards all inputs', async channel => {
  const { input, text, replacement } = await edit(channel);
  if (channel === 'email') vi.mocked(getAlertNotificationConfig).mockResolvedValue({ ...smtp, host: 'two.example.test', updated_at: nextStamp, revision: 'second' });
  else vi.mocked(getWebhookChannel).mockResolvedValue(changed);
  invalidate(channel);
  expect(save(channel)).toBeDisabled();
  expect(test(channel)).toBeDisabled();
  const discard = await screen.findByRole('button', { name: '放弃草稿并载入' }, { timeout: 5000 });
  expect(input).toHaveValue(text);
  expect(save(channel)).toBeDisabled();
  expect(test(channel)).toBeDisabled();
  fireEvent.click(discard);
  if (channel === 'email') expect(screen.getByLabelText('SMTP 服务器')).toHaveValue('two.example.test');
  else {
    expect(screen.getByLabelText('Webhook 地址')).toHaveValue('');
    expect(screen.getByText(changed.url_masked)).toBeVisible();
  }
  expect(screen.getByLabelText(replacement)).toHaveValue('');
  expect(screen.queryByText('放弃草稿并载入')).toBeNull();
  expectNoWrites();
}, 25000);

it.each([true, false])('does not display a test result after the saved version changed (pending: %s)', async pending => {
  let finish!: (next: SettingsConnectionTest) => void;
  vi.mocked(testSettingsChannel).mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  render(<NotificationSettingsPanel channel="webhook" />);
  await screen.findByText(webhook.url_masked, {}, { timeout: 5000 });
  fireEvent.click(test('webhook'));
  if (!pending) {
    await act(async () => finish(tested));
    expect(screen.getByText(tested.detail)).toBeInTheDocument();
  }
  vi.mocked(getWebhookChannel).mockResolvedValue(changed);
  invalidate('webhook');
  await screen.findByText(changed.url_masked, {}, { timeout: 5000 });
  if (pending) await act(async () => finish(tested));
  expect(screen.queryByText(tested.detail)).toBeNull();
  expect(test('webhook')).toBeEnabled();
  expect(testSettingsChannel).toHaveBeenCalledTimes(1);
  expect(saveWebhookChannel).not.toHaveBeenCalled();
}, 20000);
