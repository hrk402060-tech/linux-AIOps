import { useLayoutEffect, useState } from 'react';
import { Alert, Button, Form, Input, InputNumber, Select, Switch, Tabs } from 'antd';
import { Save } from 'lucide-react';
import type { AuthPolicy, PlatformPreferences } from '../api/system';
import { useSettingsDraft } from '../components/settings/useSettingsDraft';
import { useResource } from '../hooks/useResource';
import { applyPlatformPreferences, defaultPlatformPreferences } from '../utils/platformPreferences';
import { Panel, Failure } from './Panel';
import { read, request, useSubmit } from './request';

type Basic = Pick<PlatformPreferences, 'platform_name' | 'display_density' | 'timezone'>;
interface Preferences { basic: Basic; revisions: { basic: string } }
function useDisplay(basic?: Basic) {
  useLayoutEffect(() => {
    if (basic) applyPlatformPreferences({ ...defaultPlatformPreferences, ...basic });
    return () => applyPlatformPreferences(defaultPlatformPreferences);
  }, [basic]);
}
export function usePreferences() {
  const query = useResource(['system', 'preferences'], read<Basic>('system/preferences'), { maxAgeMs: 60_000 });
  useDisplay(query.data);
  return query.data;
}
export function useBasicSettings() {
  const query = useSettingsDraft(['system', 'basic'], read<Preferences>('system/settings'));
  useDisplay(query.data?.basic);
  return query;
}
type Properties = { query: ReturnType<typeof useBasicSettings> };
export function Settings(props: Properties) {
  return <Tabs destroyOnHidden items={[
    { key: 'basic', label: '基础设置', children: <BasicSettings {...props} /> },
    { key: 'policy', label: '登录策略', children: <Policy /> },
  ]} />;
}

function BasicSettings({ query }: Properties) {
  const action = useSubmit();
  const [saved, setSaved] = useState(false);
  const source = query.source;
  const ready = query.canSubmit && query.dirty && !!source?.revisions?.basic;
  useLayoutEffect(() => () => query.discard(), []);
  const submit = (payload: Basic) => {
    if (!ready) return;
    void action.submit(signal => request<Preferences>('system/settings/basic', 'PUT', payload,
      signal, source.revisions.basic), result => { query.saved(result); setSaved(true); }, query.refresh);
  };
  return <Panel title="平台设置" query={query}>
    {source && <Form<Basic> layout="vertical" onFinish={submit} key={source.revisions.basic} className="narrow"
      initialValues={source.basic} disabled={action.pending} onValuesChange={() => { query.edit(); setSaved(false); }}>
      <Failure error={action.error} />
      {saved && <Alert type="success" message="设置已保存" />}
      {query.conflict && <Alert type="warning" message="设置已更新，已保留当前输入。"
        action={<Button onClick={query.discard}>载入最新设置</Button>} />}
      <Form.Item name="platform_name" label="平台名称" rules={[{ required: true, whitespace: true }]}>
        <Input maxLength={120} />
      </Form.Item>
      <Form.Item name="timezone" label="时区" rules={[{ required: true }]}>
        <Select showSearch options={['UTC', ...Intl.supportedValuesOf('timeZone')].map(value => ({ value }))} />
      </Form.Item>
      <Form.Item name="display_density" label="显示密度">
        <Select options={[{ value: 'comfortable', label: '标准' }, { value: 'compact', label: '紧凑' }]} />
      </Form.Item>
      <Button htmlType="submit" type="primary" icon={<Save size={16} />} disabled={!ready} loading={action.pending}>保存设置</Button>
    </Form>}
  </Panel>;
}

const fields = [
  ['login_failure_threshold', '连续失败次数', 3, 20], ['lock_duration_seconds', '锁定时长（秒）', 60, 86400],
  ['session_ttl_seconds', '会话有效期（秒）', 900, 604800], ['session_idle_timeout_seconds', '空闲时限（秒）', 300, 604800],
  ['password_min_length', '密码最短长度', 8, 128],
] as const;

function Policy() {
  const query = useSettingsDraft(['system', 'policy'], read<AuthPolicy>('system/auth-policy'));
  const action = useSubmit();
  const [saved, setSaved] = useState(false);
  const ready = query.canSubmit && query.dirty;
  const submit = (values: Partial<AuthPolicy>) => {
    if (!ready || !query.source) return;
    const payload = { ...values, mfa_enforcement: 'off', require_mfa: false,
      allow_user_mfa_reset: query.source.allow_user_mfa_reset };
    void action.submit(signal => request<AuthPolicy>('system/auth-policy', 'PUT', payload, signal),
      result => { query.saved(result); setSaved(true); });
  };
  return <Panel title="登录策略" query={query}>
    {query.source && <Form layout="vertical" initialValues={query.source} key={query.source.updated_at}
      onValuesChange={() => { query.edit(); setSaved(false); }} onFinish={submit} disabled={action.pending}>
      <Failure error={action.error} />
      {saved && <Alert type="success" message="登录策略已保存" />}
      {query.conflict && <Alert type="warning" message="登录策略已更新"
        action={<Button onClick={query.discard}>载入最新策略</Button>} />}
      <div className="policy-fields">{fields.map(([key, name, min, max]) =>
        <Form.Item key={key} name={key} label={name} rules={[{ required: true, type: 'integer', min, max }]}>
          <InputNumber min={min} max={max} precision={0} />
        </Form.Item>)}</div>
      <Form.Item name="password_require_uppercase" label="密码必须包含大写字母" valuePropName="checked"><Switch /></Form.Item>
      <Button type="primary" htmlType="submit" icon={<Save size={16} />} disabled={!ready} loading={action.pending}>保存登录策略</Button>
    </Form>}
  </Panel>;
}
