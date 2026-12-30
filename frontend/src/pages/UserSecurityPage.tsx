import { useId, useLayoutEffect, useRef, useState } from 'react';
import { Alert, Button, Card, Descriptions, Form, Input, Modal, QRCode, Space, Tag, message } from 'antd';
import { KeyRound, RefreshCw, ShieldCheck } from 'lucide-react';
import {
  confirmOwnMfa, getOwnMfa, resetOwnMfa, setupOwnMfa,
  type MfaSelfStatus, type MfaSetup,
} from '../api/auth';
import { ResourceFailure } from '../components/ResourceFailure';
import { MfaRecoveryDialog } from '../components/MfaRecoveryDialog';
import { useResource } from '../hooks/useResource';
import { resourceGeneration, updateResource } from '../hooks/resourceStore';

interface SecurityProps { onLogout: () => void; embedded?: boolean; onRecoveryCodes?: (codes: string[]) => void }

export function UserSecurityPage(props: SecurityProps) {
  const key = ['personal-security', useId()];
  const [scope] = useState(resourceGeneration);
  const resource = useResource(key, getOwnMfa, { volatile: true });
  const denied = scope !== resourceGeneration() || (resource.error && 'status' in resource.error
    && (resource.error.status === 401 || resource.error.status === 403));
  if (denied) return <ResourceFailure title="个人安全设置" {...resource} retained={false} />;
  return <PersonalSecurityView {...props} resource={resource} statusKey={key} />;
}

function PersonalSecurityView({ embedded, onLogout, onRecoveryCodes, resource, statusKey }: SecurityProps & {
  resource: ReturnType<typeof useResource<MfaSelfStatus>>; statusKey: string[];
}) {
  const [setup, setSetup] = useState<MfaSetup | null>(null);
  const [recoveryCodes, setRecoveryCodes] = useState<string[] | null>(null);
  const [saving, setSaving] = useState(false);
  const busy = saving || setup !== null || recoveryCodes !== null;
  const { data: status, refresh, error, loading, refreshing } = resource;
  const savingRef = useRef(false);
  const mounted = useRef(false);
  useLayoutEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  const [messages, holder] = message.useMessage();
  const [modal, modalHolder] = Modal.useModal();

  const beginSetup = async () => {
    if (!status || loading || savingRef.current) return;
    savingRef.current = true;
    setSaving(true);
    try { setSetup(await setupOwnMfa()); }
    catch (error) { messages.error(error instanceof Error ? error.message : 'MFA 设置失败'); }
    finally { savingRef.current = false; setSaving(false); }
  };
  const confirm = async ({ code }: { code: string }) => {
    if (!status || !setup || savingRef.current) return;
    const scope = resourceGeneration();
    savingRef.current = true;
    setSaving(true);
    try {
      const result = await confirmOwnMfa(code);
      if (!mounted.current || scope !== resourceGeneration()) return;
      setSetup(null);
      if (onRecoveryCodes) {
        onRecoveryCodes(result.recovery_codes);
        return;
      }
      setRecoveryCodes(result.recovery_codes);
      updateResource<MfaSelfStatus>(statusKey, (current) => ({ ...current, enabled: true }));
    } catch (error) { messages.error(error instanceof Error ? error.message : 'MFA 验证失败'); }
    finally { savingRef.current = false; setSaving(false); }
  };
  const reset = () => {
    if (!status?.can_disable || loading || savingRef.current) return;
    modal.confirm({
      title: '关闭个人 MFA？',
      content: '关闭后当前会话会失效，需要重新登录；强制策略下无法关闭。',
      okText: '确认关闭', cancelText: '取消',
      onOk: async () => {
        if (savingRef.current) return;
        savingRef.current = true;
        setSaving(true);
        try { await resetOwnMfa(); messages.success('MFA 已关闭'); onLogout(); }
        catch (error) { messages.error(error instanceof Error ? error.message : 'MFA 关闭失败'); }
        finally { savingRef.current = false; setSaving(false); }
      },
    });
  };

  const refreshButton = <Button aria-label="刷新个人安全设置" icon={<RefreshCw size={17} />} loading={loading || refreshing}
    disabled={busy} onClick={() => void refresh()} />;
  const statusTag = status ? status.enabled ? <Tag color="green">已启用</Tag> : <Tag>未启用</Tag>
    : <Tag>{loading ? '加载中' : '状态未知'}</Tag>;

  return <section className={embedded ? 'user-security-settings' : 'system-page'} aria-label="个人 MFA">{holder}{modalHolder}
    {!embedded ? <div className="page-heading">
      <div><h1>个人安全</h1><p className="page-subtitle">管理个人 MFA 与账号安全状态，保护你的登录身份。</p></div>
      {refreshButton}
    </div> : null}
    <ResourceFailure title="个人安全设置" {...resource} retained={!!status} />
      <Card title={<><ShieldCheck size={17} /> MFA 多因素认证</>} extra={<Space size={8}>{statusTag}{embedded ? refreshButton : null}</Space>}>
        {status?.required ? <Alert type="warning" showIcon message="当前策略要求保持 MFA 绑定" description="如需重置，请联系管理员调整策略或执行管理员重置。" /> : null}
        <div style={{ marginTop: 16 }}>
          {status ? !status.enabled ? <Button type="primary" icon={<KeyRound size={16} />} disabled={refreshing || !!error} loading={saving} onClick={() => void beginSetup()}>启用 MFA</Button>
            : status.can_disable ? <Button danger disabled={refreshing || !!error} loading={saving} onClick={reset}>关闭 MFA</Button> : <Tag color="orange">由管理员策略强制</Tag> : null}
        </div>
      </Card>
    <Modal title="扫码绑定 MFA" open={setup !== null} footer={null} onCancel={() => { if (!savingRef.current) setSetup(null); }}
      closable={!saving} maskClosable={!saving} keyboard={!saving} destroyOnHidden>
      {setup ? <>
        <div style={{ display: 'flex', justifyContent: 'center', padding: '20px 0 12px' }}>
          <QRCode type="svg" value={setup.otpauth_uri} size={220} aria-label="MFA 二维码" />
        </div>
        <details style={{ marginBottom: 16 }}>
          <summary style={{ cursor: 'pointer', color: '#1677ff' }}>无法扫码时手动绑定</summary>
          <Descriptions column={1} size="small" style={{ marginTop: 12 }} items={[
            { key: 'secret', label: '绑定密钥', children: <code>{setup.secret}</code> },
            { key: 'uri', label: '绑定地址', children: <code style={{ wordBreak: 'break-all' }}>{setup.otpauth_uri}</code> },
          ]} />
        </details>
        <Form layout="vertical" onFinish={(values) => void confirm(values)}>
          <Form.Item name="code" label="验证器验证码" rules={[{ required: true, pattern: /^\d{6}$/, message: '请输入 6 位数字验证码' }]}>
            <Input autoComplete="one-time-code" inputMode="numeric" maxLength={6} disabled={saving} />
          </Form.Item>
          <Button block type="primary" htmlType="submit" loading={saving}>确认启用</Button>
        </Form>
      </> : null}
    </Modal>
    {recoveryCodes && <MfaRecoveryDialog codes={recoveryCodes} onSaved={() => { setRecoveryCodes(null); onLogout(); }} />}
  </section>;
}
