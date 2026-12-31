import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { ConfigProvider } from 'antd';
import { beforeEach, expect, it, vi } from 'vitest';
import { NotificationSettingsPanel } from './NotificationSettingsPanel';
import { getWebhookChannel, saveWebhookChannel, testSettingsChannel } from '../../api/settingsNotifications';
import { getAlertNotificationConfig } from '../../api/alertNotifications';

vi.mock('../../api/alertNotifications', () => ({ getAlertNotificationConfig: vi.fn() }));

vi.mock('../../api/settingsNotifications', () => ({
  getWebhookChannel: vi.fn(), saveWebhookChannel: vi.fn(), testSettingsChannel: vi.fn(),
}));
const channel = { enabled: true, url_masked: 'https://hooks.example/****', token_configured: true, updated_at: null, revision: 'initial' };
beforeEach(() => {
  vi.clearAllMocks(); vi.mocked(getWebhookChannel).mockResolvedValue(channel);
  vi.mocked(saveWebhookChannel).mockResolvedValue(channel);
});
const mount = () => render(<ConfigProvider theme={{ token: { motion: false } }}><NotificationSettingsPanel channel="webhook" /></ConfigProvider>);
it('retries an unavailable channel without leaving settings', async () => {
  vi.mocked(getWebhookChannel).mockRejectedValueOnce(new Error('渠道暂不可用'));
  const view = mount();
  expect(view.container.querySelector('.ant-skeleton')).not.toBeNull();
  await screen.findByText('渠道暂不可用');
  fireEvent.click(screen.getByRole('button', { name: /重\s*试/ }));
  expect(await screen.findByText(channel.url_masked)).toBeVisible();
  expect(getWebhookChannel).toHaveBeenCalledTimes(2);
});

it('keeps a pending SMTP draft mounted while testing the saved channel', async () => {
  vi.mocked(getAlertNotificationConfig).mockResolvedValue({
    enabled: true, configured: true, host: 'smtp.example', port: 465, security: 'ssl',
    username: '', sender: '', recipients: [], password_configured: true, updated_at: null, revision: 'initial',
  });
  let complete!: (value: Awaited<ReturnType<typeof testSettingsChannel>>) => void;
  vi.mocked(testSettingsChannel).mockImplementationOnce(() => new Promise(resolve => { complete = resolve; }));
  render(<NotificationSettingsPanel channel="email" />);
  const input = await screen.findByLabelText('SMTP 服务器');
  fireEvent.change(input, { target: { value: 'unsubmitted.example' } });
  fireEvent.click(screen.getByRole('button', { name: '发送测试邮件' }));
  expect(input).toBeInTheDocument();
  await act(async () => complete({ ok: false, detail: '通道超时', checked_at: '2026-11-17T00:00:00Z' }));
  expect(screen.getByLabelText('SMTP 服务器')).toHaveValue('unsubmitted.example');
});
it('does not expose stored URL/token and preserves failed replacement input', async () => {
  mount();
  const url = await screen.findByLabelText('Webhook 地址');
  expect(url).toHaveValue('');
  expect(screen.getByLabelText('认证密钥')).toHaveValue('');
  fireEvent.change(url, { target: { value: 'https://hooks.example/new' } });
  fireEvent.change(screen.getByLabelText('认证密钥'), { target: { value: 'pending-private-key' } });
  vi.mocked(saveWebhookChannel).mockRejectedValueOnce(new Error('保存冲突'));
  fireEvent.click(screen.getByRole('button', { name: '保存消息渠道' }));
  expect(await screen.findByText('保存冲突')).toBeInTheDocument();
  expect(url).toHaveValue('https://hooks.example/new');
  expect(screen.getByLabelText('认证密钥')).toHaveValue('pending-private-key');
});
it('displays the actual saved-channel test failure', async () => {
  mount();
  await screen.findByText(channel.url_masked);
  vi.mocked(testSettingsChannel).mockResolvedValue({ ok: false, detail: '对端拒绝认证', checked_at: '2026-11-17T00:00:00Z' });
  fireEvent.click(screen.getByRole('button', { name: '测试已保存渠道' }));
  expect(await screen.findByText('对端拒绝认证')).toBeInTheDocument();
  expect(testSettingsChannel).toHaveBeenCalledWith('webhook');
  expect(saveWebhookChannel).not.toHaveBeenCalled();
});
it('rejects insecure webhook addresses before saving', async () => {
  mount(); await screen.findByLabelText('Webhook 地址');
  fireEvent.change(screen.getByLabelText('Webhook 地址'), { target: { value: 'http://hooks.example/private' } });
  fireEvent.click(screen.getByRole('button', { name: '保存消息渠道' }));
  await waitFor(() => expect(screen.getByText('请输入不含用户信息和片段的 HTTPS 地址')).toBeInTheDocument());
  expect(saveWebhookChannel).not.toHaveBeenCalled();
});
