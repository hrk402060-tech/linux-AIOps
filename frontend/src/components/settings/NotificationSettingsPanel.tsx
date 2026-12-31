import { useLayoutEffect, useRef, useState } from 'react';
import { Alert, Button, Checkbox, Form, Input, Skeleton, Space, Switch, Tag } from 'antd';
import { FlaskConical, Save } from 'lucide-react';
import { getAlertNotificationConfig, type AlertNotificationConfig } from '../../api/alertNotifications';
import { AlertNotificationConfigForm, useChannelVersion } from '../events/AlertNotificationConfigForm';
import { ApiError } from '../../api/client';
import { getWebhookChannel, saveWebhookChannel, testSettingsChannel, type WebhookChannel, type WebhookChannelInput, type SettingsConnectionTest } from '../../api/settingsNotifications';
import { formatPlatformDateTime } from '../../utils/platformPreferences';
import { ResourceFailure } from '../ResourceFailure';
import { keyOf, resourceGeneration } from '../../hooks/resourceStore';
import { useSettingsDraft } from './useSettingsDraft';
import { SettingsConflict } from './SettingsConflict';
import '../events/AlertNotifications.css';

type Channel = 'email' | 'webhook';
type SavedChannel = AlertNotificationConfig | WebhookChannel;
type ChannelDraft = ReturnType<typeof useSettingsDraft<SavedChannel>>;
type Feedback = {
  version: string;
  message: string;
  type: 'success' | 'error';
  checkedAt?: SettingsConnectionTest['checked_at'];
};

export function NotificationSettingsPanel({ channel }: { channel: 'email' | 'webhook' }) {
  return <NotificationChannel key={channel} channel={channel} />;
}
function useChannelActions(channel: Channel, settings: ChannelDraft) {
  const revision = useChannelVersion(settings);
  const [working, setWorking] = useState(false);
  const [feedback, setFeedback] = useState<Feedback>();
  const [reset, setReset] = useState(0);
  const mutation = useRef(false);
  const current = useRef<ChannelDraft>();
  const version = keyOf([settings.data]);
  useLayoutEffect(() => {
    current.current = settings;
    return () => { current.current = undefined; };
  });
  useLayoutEffect(() => {
    if (feedback && (feedback.version !== version || settings.error)) setFeedback(undefined);
  }, [version, feedback, settings.error]);
  const clear = () => { setReset(value => value + 1); setFeedback(undefined); };
  const saved = (next: SavedChannel) => {
    if (current.current?.denied || !current.current) return;
    if (current.current.data !== settings.data && keyOf([next]) !== keyOf([current.current.data])) return;
    settings.saved(next);
    clear();
    setFeedback({ version: keyOf([next]), message: channel === 'email' ? '通知配置已保存' : '消息渠道已保存', type: 'success' });
  };
  const run = async (values?: WebhookChannelInput) => {
    if (mutation.current || revision.blocked || !settings.source || !current.current?.canSubmit || current.current.data !== settings.data
      || (values ? channel !== 'webhook' : !settings.data?.enabled)) return;
    const generation = resourceGeneration();
    const valid = () => generation === resourceGeneration() && current.current?.canSubmit && current.current.data === settings.data;
    mutation.current = true; setWorking(true); setFeedback(undefined);
    try {
      if (values) {
        const next = await saveWebhookChannel({
          enabled: values.enabled, ...(values.url?.trim() ? { url: values.url.trim() } : {}),
          ...(values.token ? { token: values.token } : {}), clear_token: values.clear_token ?? false,
        }, settings.source.revision);
        if (!next?.revision?.trim()) {
          if (generation === resourceGeneration() && current.current && !current.current.denied) revision.onConflict();
          return;
        }
        if (generation === resourceGeneration()) saved(next);
        return;
      }
      const next = await testSettingsChannel(channel);
      if (valid()) setFeedback({ version, type: next.ok ? 'success' : 'error', message: next.detail, checkedAt: next.checked_at });
    } catch (cause) {
      if (valid() && values && cause instanceof ApiError && cause.status === 409) revision.onConflict();
      else if (valid()) setFeedback({ version, type: 'error', message: cause instanceof Error ? cause.message
        : values ? '消息渠道保存失败' : '通知测试失败' });
    } finally { mutation.current = false; if (current.current) setWorking(false); }
  };
  const discard = () => { clear(); revision.discard(); };
  return { working, feedback, reset, run, saved, discard, revision };
}

function NotificationChannel({ channel }: { channel: Channel }) {
  const settings = useSettingsDraft<SavedChannel>(
    channel === 'email' ? ['alert-notification-config'] : ['system', 'notification-channel'],
    channel === 'email' ? getAlertNotificationConfig : getWebhookChannel,
  );
  const smtp = settings.source && 'host' in settings.source ? settings.source : null;
  const webhook = settings.source && 'url_masked' in settings.source ? settings.source : null;
  const { working, feedback, reset, run, saved, discard, revision } = useChannelActions(channel, settings);
  const blocked = working || revision.blocked;
  return <section aria-label={channel === 'email' ? '邮件配置' : 'Webhook 配置'}>
    <ResourceFailure title="通知渠道" {...settings} retained={!!settings.data} />
    {settings.loading && !settings.source ? <Skeleton active /> : null}
    {settings.source ? <>
    {revision.warning}
    {revision.conflict && <SettingsConflict onDiscard={discard} disabled={working || revision.discardBlocked} />}
    {feedback && <Alert showIcon type={feedback.type} message={feedback.message}
      description={feedback.checkedAt && formatPlatformDateTime(feedback.checkedAt)} />}
    {smtp && <AlertNotificationConfigForm key={reset} config={smtp} writable disabled={working}
      saveBlocked={blocked} onEdit={settings.edit} onSaved={saved} onConflict={revision.onConflict} />}
    {webhook && <WebhookForm key={reset} webhook={webhook} blocked={blocked} working={working}
      edit={settings.edit} onSave={run} />}
    <div className="settings-section">
      <Button icon={<FlaskConical size={16} />} disabled={blocked || !settings.data?.enabled} loading={working} onClick={() => void run()}>
        {channel === 'email' ? '发送测试邮件' : '测试已保存渠道'}
      </Button>
    </div>
    </> : null}
  </section>;
}

function WebhookForm({ webhook, blocked, working, edit, onSave }: {
  webhook: WebhookChannel; blocked: boolean; working: boolean; edit: () => void; onSave: (values: WebhookChannelInput) => Promise<void>;
}) {
  const [form] = Form.useForm<WebhookChannelInput>();
  useLayoutEffect(() => {
    form.setFieldsValue({ enabled: webhook.enabled, url: '', token: '', clear_token: false });
  }, [webhook, form]);
  return <Form form={form} layout="vertical" disabled={working} onValuesChange={edit} clearOnDestroy autoComplete="off"
      className="platform-settings-form" onFinish={values => { if (!blocked) void onSave(values); }}>
      <Form.Item name="enabled" label="启用消息渠道" valuePropName="checked"><Switch /></Form.Item>
      <Form.Item name="url" label="Webhook 地址" rules={[{ validator: (_, value?: string) => {
        if (!value?.trim()) return webhook.url_masked || !form.getFieldValue('enabled') ? Promise.resolve() : Promise.reject(new Error('请输入 Webhook 地址'));
        try {
          const url = new URL(value.trim());
          return url.protocol === 'https:' && !url.username && !url.password && !url.hash
            ? Promise.resolve() : Promise.reject(new Error('请输入不含用户信息和片段的 HTTPS 地址'));
        } catch { return Promise.reject(new Error('Webhook 地址无效')); }
      } }]}><Input.Password autoComplete="new-password" placeholder={webhook.url_masked ? '留空保留已保存地址' : 'https://'} /></Form.Item>
      <Form.Item name="token" label="认证密钥"><Input.Password autoComplete="new-password" placeholder={webhook.token_configured ? '留空保留已保存密钥' : '可选'} /></Form.Item>
      <Form.Item name="clear_token" valuePropName="checked"><Checkbox>清除已保存密钥</Checkbox></Form.Item>
      <Space wrap className="platform-settings-actions">
        <Button type="primary" htmlType="submit" loading={working} disabled={blocked} icon={<Save size={16} />}>保存消息渠道</Button>
        <Tag>{webhook.token_configured ? '密钥已保存' : '未保存认证密钥'}</Tag>
        {webhook.url_masked ? <Tag>{webhook.url_masked}</Tag> : null}
      </Space>
    </Form>;
}
