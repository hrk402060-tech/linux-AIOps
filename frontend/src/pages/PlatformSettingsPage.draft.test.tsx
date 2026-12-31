import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { ConfigProvider } from 'antd';
import { beforeEach, expect, it, vi } from 'vitest';
import { getPlatformSettings, savePlatformSettings, type PlatformSettingsResponse } from '../api/system';
import { PlatformSettingsPage } from './PlatformSettingsPage';

vi.mock('../api/system', () => ({ getPlatformSettings: vi.fn(), savePlatformSettings: vi.fn() }));
vi.mock('../components/AuthPolicyPanel', () => ({ AuthPolicyPanel: () => <div>策略面板</div> }));
vi.mock('../components/AISettingsPanel', () => ({ AISettingsPanel: () => null }));
vi.mock('../components/settings/IdentitySettingsPanel', () => ({ IdentitySettingsPanel: () => null }));
vi.mock('../components/settings/NotificationSettingsPanel', () => ({ NotificationSettingsPanel: () => null }));
vi.mock('../components/settings/StorageSettingsPanel', () => ({ StorageSettingsPanel: () => null }));

const sample = (name: string, revision: string) => ({
  settings: { basic: { platform_name: name, timezone: 'Asia/Shanghai', display_density: 'comfortable', default_page: 'dashboard' } },
  revisions: { basic: revision },
} as PlatformSettingsResponse);
const page = (id = 'a', onBack = vi.fn()) => <ConfigProvider theme={{ token: { motion: false } }}>
  <PlatformSettingsPage currentUser={{ id, username: id, role: 'admin', display_name: null, enabled: true,
    created_at: '', last_login_at: null, must_change_password: false }} onBack={onBack} />
</ConfigProvider>;
const click = (name: string) => fireEvent.click(screen.getByRole('button', { name }));
const edit = async (name = '本地草稿') => {
  const input = await screen.findByDisplayValue('初始名称', {}, { timeout: 5000 });
  fireEvent.change(input, { target: { value: name } });
};

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(getPlatformSettings).mockResolvedValue(sample('初始名称', 'first'));
  vi.mocked(savePlatformSettings).mockResolvedValue(sample('已保存名称', 'saved'));
});

it('keeps typing during revalidation and uses the newer revision only after confirmation', async () => {
  render(page());
  const input = await screen.findByDisplayValue('初始名称', {}, { timeout: 5000 });
  let complete!: (data: PlatformSettingsResponse) => void;
  vi.mocked(getPlatformSettings).mockReturnValueOnce(new Promise(resolve => { complete = resolve; }));
  click('刷新系统设置');
  fireEvent.change(input, { target: { value: '本地草稿' } });
  await act(async () => complete(sample('远端新名称', 'next')));
  expect(input).toHaveValue('本地草稿');
  click('载入最新设置');
  click('继续编辑');
  expect(input).toHaveValue('本地草稿');
  click('载入最新设置');
  click('放弃草稿并载入');
  const updated = await screen.findByDisplayValue('远端新名称');
  expect(savePlatformSettings).not.toHaveBeenCalled();
  fireEvent.change(updated, { target: { value: '已保存名称' } });
  click('保存设置');
  await screen.findByText('设置已保存');
  expect(savePlatformSettings).toHaveBeenCalledWith('basic', expect.objectContaining({ platform_name: '已保存名称' }), 'next');
  click('安全设置');
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(screen.getByText('策略面板')).toBeVisible();
}, 25000);

it('does not ask for untouched settings and requests confirmation before losing a category draft', async () => {
  render(page());
  await screen.findByDisplayValue('初始名称', {}, { timeout: 5000 });
  click('安全设置');
  expect(screen.queryByRole('dialog')).toBeNull();
  click('基本设置');
  await edit();
  click('安全设置');
  const dialog = within(screen.getByRole('dialog'));
  fireEvent.click(dialog.getByRole('button', { name: '继续编辑' }));
  expect(screen.getByDisplayValue('本地草稿')).toBeVisible();
  click('安全设置');
  click('放弃草稿并离开');
  expect(screen.getByText('策略面板')).toBeVisible();
  click('基本设置');
  expect(await screen.findByDisplayValue('初始名称')).toBeVisible();
  expect(savePlatformSettings).not.toHaveBeenCalled();
}, 25000);

it('drops pending navigation and the old form when the active user changes', async () => {
  const back = vi.fn();
  const view = render(page('a', back));
  await edit();
  click('返回工作台');
  expect(back).not.toHaveBeenCalled();
  await waitFor(() => expect(screen.getByRole('dialog')).toBeVisible(), { timeout: 5000 });
  vi.mocked(getPlatformSettings).mockResolvedValue(sample('乙账号配置', 'other'));
  view.rerender(page('b', back));
  await screen.findByDisplayValue('乙账号配置');
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(screen.queryByDisplayValue('本地草稿')).toBeNull();
  expect(back).not.toHaveBeenCalled();
}, 20000);

it('keeps edits after temporary failure and dismisses any confirmation on revoked permission', async () => {
  render(page());
  await edit();
  vi.mocked(getPlatformSettings).mockRejectedValueOnce(new Error('暂时不可用'));
  click('刷新系统设置');
  await screen.findByText('暂时不可用');
  expect(screen.getByDisplayValue('本地草稿')).toBeVisible();
  expect(screen.queryByText('载入最新设置')).toBeNull();
  let revoke!: (e: Error) => void;
  vi.mocked(getPlatformSettings).mockReturnValueOnce(new Promise((_, reject) => { revoke = reject; }));
  click('刷新系统设置');
  click('安全设置');
  await waitFor(() => expect(screen.getByRole('dialog')).toBeVisible(), { timeout: 5000 });
  await act(async () => revoke(Object.assign(new Error('权限失效'), { status: 403 })));
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  expect(screen.queryByDisplayValue('本地草稿')).toBeNull();
  expect(screen.queryByText('策略面板')).toBeNull();
}, 25000);
