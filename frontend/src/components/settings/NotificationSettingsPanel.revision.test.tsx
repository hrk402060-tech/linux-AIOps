import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { ConfigProvider } from 'antd';
import { afterEach, expect, it, vi } from 'vitest';
import { NotificationSettingsPanel } from './NotificationSettingsPanel';
import { AlertNotificationsTab } from '../events/AlertNotificationsTab';

const smtp = {
  revision: 'first', configured: true, enabled: true, host: 'one.example.test', port: 587, security: 'starttls',
  username: '', sender: 'admin@example.test', recipients: ['qa@example.test'], password_configured: true, updated_at: null,
};
const webhook = { revision: 'first', enabled: true, url_masked: 'https://one.example.test/***', token_configured: true, updated_at: null };
const entries = ['email', 'webhook', 'alerts'] as const;
type Entry = typeof entries[number];
const result = (body: unknown, status = 200) => ({ ok: status < 400, status, json: async () => body });
const pathFor = (page: Entry) => page === 'webhook' ? '/api/v1/system/notification-channel' : '/api/v1/alert-notification-config';
const settingFor = (page: Entry) => page === 'webhook' ? webhook : smtp;
const field = (page: Entry) => page === 'webhook' ? 'Webhook 地址' : 'SMTP 服务器';
const text = (page: Entry) => page === 'webhook' ? 'https://draft.example.test/path' : 'draft.example.test';
const secret = (page: Entry) => page === 'webhook' ? '认证密钥' : 'SMTP 密码';
const save = (page: Entry) => screen.getByText(page === 'webhook' ? '保存消息渠道' : '保存通知配置').closest('button')!;
const discard = (page: Entry) => page === 'alerts' ? '放弃草稿并加载最新配置' : '放弃草稿并载入';

function server(page: Entry) {
  const base = settingFor(page);
  const read = vi.fn(() => Promise.resolve(result(base)));
  const write = vi.fn((_init: RequestInit) => Promise.resolve(result({ detail: '当前配置版本已变化' }, 409)));
  vi.stubGlobal('fetch', vi.fn((path: string, init: RequestInit) => {
    if (path.startsWith('/api/v1/alert-notifications?')) return Promise.resolve(result({ items: [], total: 0 }));
    if (path !== pathFor(page)) throw new Error('unexpected request');
    if (!init.method || init.method === 'GET') return read();
    return write(init);
  }));
  return { read, write, base };
}
const view = (page: Entry, id = 'first') => <ConfigProvider theme={{ token: { motion: false } }}>
  {page === 'alerts' ? <AlertNotificationsTab currentUser={{ role: 'admin', id }} /> : <NotificationSettingsPanel channel={page} />}
</ConfigProvider>;

async function edit(page: Entry) {
  const mount = render(view(page));
  const input = await screen.findByLabelText(field(page), {}, { timeout: 5000 });
  fireEvent.change(input, { target: { value: text(page) } });
  fireEvent.change(screen.getByLabelText(secret(page)), { target: { value: 'synthetic-input-only' } });
  return mount;
}
afterEach(() => vi.unstubAllGlobals());

it.each(entries)('sends only the original revision in the %s write header', async page => {
  const { write } = server(page);
  await edit(page);
  fireEvent.click(save(page));
  await waitFor(() => expect(write).toHaveBeenCalledTimes(1), { timeout: 5000 });
  const [request] = write.mock.calls[0];
  expect(request.method).toBe(page === 'webhook' ? 'PUT' : 'PATCH');
  expect(new Headers(request.headers).get('If-Match')).toBe('first');
  expect(JSON.parse(String(request.body))).not.toHaveProperty('revision');
}, 20000);

it.each(entries)('keeps %s input on 409 and only re-reads the latest settings until explicit discard', async page => {
  const { read, write, base } = server(page);
  await edit(page);
  read.mockResolvedValue(result({ ...base, revision: 'second' }));
  fireEvent.click(save(page));
  await waitFor(() => expect(write).toHaveBeenCalledTimes(1), { timeout: 5000 });
  await waitFor(() => expect(read).toHaveBeenCalledTimes(2), { timeout: 3000 });
  const action = await screen.findByText(discard(page), {}, { timeout: 4000 });
  expect(screen.getByLabelText(field(page))).toHaveValue(text(page));
  expect(screen.getByLabelText(secret(page))).toHaveValue('synthetic-input-only');
  expect(save(page)).toBeDisabled();
  fireEvent.click(action);
  expect(screen.getByLabelText(secret(page))).toHaveValue('');
  expect(save(page)).toBeEnabled();
  expect(write).toHaveBeenCalledTimes(1);
  expect(read).toHaveBeenCalledTimes(2);
}, 25000);

it.each(entries)('prevents unconditional %s writes when the server does not provide the edit revision', async page => {
  const { read, write, base } = server(page);
  read.mockResolvedValue(result({ ...base, revision: undefined }));
  render(view(page));
  await screen.findByLabelText(field(page), {}, { timeout: 5000 });
  expect(save(page)).toBeDisabled();
  expect(screen.getByText(/缺少版本/)).toBeVisible();
  await act(async () => { fireEvent.submit(save(page).closest('form')!); });
  expect(write).not.toHaveBeenCalled();
}, 25000);

it.each(entries)('never treats an incomplete %s write receipt as confirmed or retries automatically', async page => {
  const { write, base, read } = server(page);
  await edit(page);
  write.mockResolvedValueOnce(result({ ...base, revision: '' }));
  fireEvent.click(save(page));
  await waitFor(() => expect(write).toHaveBeenCalledTimes(1), { timeout: 5000 });
  await waitFor(() => expect(read).toHaveBeenCalledTimes(2), { timeout: 5000 });
  await screen.findByText(discard(page), {}, { timeout: 5000 });
  expect(screen.getByLabelText(field(page))).toHaveValue(text(page));
  expect(screen.getByLabelText(secret(page))).toHaveValue('synthetic-input-only');
  expect(screen.queryByText(/通知配置已保存|消息渠道已保存/)).toBeNull();
  expect(save(page)).toBeDisabled();
  expect(write).toHaveBeenCalledTimes(1);
}, 25000);
