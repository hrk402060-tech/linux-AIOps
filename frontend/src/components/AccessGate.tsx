import { useEffect, useRef, useState } from 'react';
import { Alert, Button, Descriptions, Form, Input, Modal, QRCode, Segmented } from 'antd';
import { ArrowRight, CircleHelp, ExternalLink, Eye, EyeOff, KeyRound, Layers, LockKeyhole, UserRound } from 'lucide-react';

import { ApiError } from '../api/client';
import {
  confirmMfaEnrollment, login, startMfaEnrollment,
  type AuthUser, type MfaEnrollmentSetup,
} from '../api/auth';
import type { PetState } from './LoginCompanion';
import { LoginPlatformScene } from './LoginPlatformScene';
import { BrandMark } from './BrandMark';
import { getIdentityOptions, loginLdap, type IdentityOptions } from '../api/identitySources';
import { IdentityMfaGate } from './IdentityMfaGate';
import './AccessGate.css';

function publicSupportUrl(value?: string): string | undefined {
  if (!value) return;
  try {
    const url = new URL(value);
    if (url.protocol === 'https:' && !url.username && !url.password) return url.href;
  } catch { return; }
}

export function AccessGate({ onAuthenticated }: { onAuthenticated: (user: AuthUser) => void }) {
  const [loading, setLoading] = useState(false);
  const [petState, setPetState] = useState<PetState>('idle');
  const [mfaRequired, setMfaRequired] = useState(false);
  const [enrollmentSetup, setEnrollmentSetup] = useState<MfaEnrollmentSetup | null>(null);
  const [enrollmentRecoveryCodes, setEnrollmentRecoveryCodes] = useState<string[] | null>(null);
  const [enrollmentError, setEnrollmentError] = useState('');
  const [errorMessage, setErrorMessage] = useState('');
  const [passwordVisible, setPasswordVisible] = useState(false);
  const [help, setHelp] = useState<'account' | 'password'>();
  const [identityOptions, setIdentityOptions] = useState<IdentityOptions>({ local_login_enabled: true, ldap_enabled: false, oidc_enabled: false });
  const [loginMethod, setLoginMethod] = useState<'local' | 'ldap'>('local');
  const [identityMfa, setIdentityMfa] = useState(() => new URLSearchParams(window.location.search).has('identity_mfa'));
  const [form] = Form.useForm();
  const loadingRef = useRef(false);
  const successTimer = useRef<number | undefined>(undefined);
  const clearIdentityFlow = () => {
    setIdentityMfa(false);
    const url = new URL(window.location.href);
    url.searchParams.delete('identity_mfa');
    window.history.replaceState(null, '', url);
  };
  useEffect(() => () => {
    if (successTimer.current !== undefined) window.clearTimeout(successTimer.current);
  }, []);
  useEffect(() => {
    let active = true;
    getIdentityOptions().then((options) => {
      if (!active) return;
      setIdentityOptions(options);
      if (!options.local_login_enabled && options.ldap_enabled) setLoginMethod('ldap');
    }).catch((cause: unknown) => {
      if (active) setErrorMessage(cause instanceof Error ? cause.message : '登录方式加载失败');
    });
    return () => { active = false; };
  }, []);

  const authenticate = async ({ username, password, otp_code }: {
    username: string; password: string; otp_code?: string;
  }) => {
    if (loadingRef.current || successTimer.current !== undefined || enrollmentSetup || enrollmentRecoveryCodes) return;
    loadingRef.current = true;
    setLoading(true);
    setPetState('loading');
    setErrorMessage('');
    try {
      const user = await (loginMethod === 'ldap' ? loginLdap : login)(username.trim(), password, otp_code);
      setPetState('success');
      successTimer.current = window.setTimeout(() => {
        setPetState('welcome');
        onAuthenticated(user);
      }, 1300);
    } catch (error) {
      if (error instanceof ApiError && error.code === 'mfa_required') {
        setMfaRequired(true);
        setPetState('idle');
      } else {
        if (error instanceof ApiError && error.code === 'mfa_setup_required') {
          setMfaRequired(false);
          if (loginMethod === 'ldap') { setIdentityMfa(true); setPetState('idle'); return; }
          try {
            const setup = await startMfaEnrollment(username.trim(), password);
            setEnrollmentSetup(setup);
            setEnrollmentError('');
            setErrorMessage('');
            setPetState('idle');
          } catch (enrollmentError) {
            setPetState('failure');
            setErrorMessage(enrollmentError instanceof Error ? enrollmentError.message : 'MFA 绑定启动失败');
          }
        } else {
          setPetState('failure');
          setErrorMessage(error instanceof Error ? error.message : '登录失败');
        }
      }
    } finally {
      if (successTimer.current === undefined) {
        loadingRef.current = false;
        setLoading(false);
      }
    }
  };

  return (
    <main className="platform-login" data-state={petState}>
      <div className="pl-screen">
        <header className="pl-header">
          <div className="pl-brand">
            <BrandMark size={21} />
            <span className="pl-brand-copy"><strong>Linux 智能综合运维平台</strong><small>Operations Platform</small></span>
          </div>
          <button className="pl-header-help" type="button" aria-label="登录帮助" onClick={() => setHelp('account')}>
            <CircleHelp size={17} aria-hidden="true" /><span>登录帮助</span>
          </button>
        </header>
        <div className="pl-main">
          <section className="pl-identity" aria-labelledby="platform-login-title">
            <p className="pl-eyebrow">OPERATIONS PLATFORM</p>
            <h1 id="platform-login-title"><span>Linux 智能</span><span>综合运维平台</span></h1>
            <p className="pl-intro">连接资产、监控、自动化与安全治理。</p>
            <ul className="pl-highlights" aria-label="平台能力">
              <li>统一纳管服务器资产与运维凭据</li>
              <li>只读巡检、告警研判、漏洞治理闭环</li>
              <li>AI 辅助分析，关键操作始终由人确认</li>
            </ul>
          </section>
          <section className="pl-architecture" aria-label="平台架构">
            <LoginPlatformScene state={petState} />
          </section>
          <section className="pl-auth" aria-labelledby="platform-login-heading">
            <div className="pl-auth-heading">
              <h2 id="platform-login-heading">登录工作台</h2>
              <p>欢迎回来，请使用平台账号登录</p>
            </div>
            {identityOptions.local_login_enabled && identityOptions.ldap_enabled ? <Segmented
              aria-label="登录方式" value={loginMethod} style={{ marginBottom: 18 }} disabled={loading}
              options={[{ value: 'local', label: '平台账号' }, { value: 'ldap', label: 'LDAP / AD' }]}
              onChange={(value) => { setLoginMethod(value as 'local' | 'ldap'); setMfaRequired(false); form.resetFields(['password', 'otp_code']); }} /> : null}
            {identityOptions.local_login_enabled || identityOptions.ldap_enabled ? <Form form={form} layout="vertical" requiredMark={false} onFinish={authenticate}
              onValuesChange={() => setErrorMessage('')}>
              <Form.Item name="username" label="用户名"
                rules={[{ required: true, whitespace: true, message: '请输入用户名' }]}>
                <Input size="large" prefix={<UserRound size={18} aria-hidden="true" />}
                  autoComplete="username" maxLength={64} placeholder="请输入用户名" disabled={loading}
                  onFocus={() => { if (!loadingRef.current) setPetState('input'); }}
                  onBlur={() => { if (!loadingRef.current) setPetState('idle'); }} />
              </Form.Item>
              <div className="pl-password-field">
                <button className="pl-forgot" type="button" onClick={() => setHelp('password')}>忘记密码？</button>
                <Form.Item name="password" label="密码" rules={[{ required: true, message: '请输入密码' }]}>
                  <Input size="large" type={passwordVisible ? 'text' : 'password'}
                    prefix={<LockKeyhole size={18} aria-hidden="true" />}
                    suffix={<button className="pl-eye" type="button"
                      aria-label={passwordVisible ? '隐藏密码' : '显示密码'} aria-pressed={passwordVisible}
                      disabled={loading} onClick={() => setPasswordVisible((value) => !value)}>
                      {passwordVisible ? <EyeOff size={18} aria-hidden="true" /> : <Eye size={18} aria-hidden="true" />}
                    </button>}
                    autoComplete="current-password" maxLength={128} placeholder="请输入密码" disabled={loading}
                    onFocus={() => { if (!loadingRef.current) setPetState('closed'); }}
                    onBlur={() => { if (!loadingRef.current) setPetState('idle'); }} />
                </Form.Item>
              </div>
              {mfaRequired ? <Form.Item name="otp_code" label="MFA 验证码"
                extra="输入验证器的 6 位验证码，或一次性恢复码">
                <Input size="large" autoComplete="one-time-code" maxLength={32}
                  placeholder="输入 MFA 验证码" disabled={loading} />
              </Form.Item> : null}
              <div className="pl-feedback">
                {errorMessage ? <p className="pl-error" role="alert">{errorMessage}</p>
                  : <p role="status" aria-live="polite">{petState === 'success'
                    ? '验证成功，正在进入工作台' : loading ? '正在验证账号，请稍候' : ''}</p>}
              </div>
              <Button className="pl-submit" block size="large" type="primary" htmlType="submit"
                aria-label={mfaRequired ? '验证并登录' : '登录'} loading={loading} disabled={loading}>
                <span>{mfaRequired ? '验证并登录' : '登录'}</span>
                {!loading ? <ArrowRight size={18} aria-hidden="true" /> : null}
              </Button>
            </Form> : null}
            {identityOptions.oidc_enabled ? <Button block style={{ marginTop: 12 }} href="/api/v1/auth/identity/oidc/start">
              通过统一身份登录
            </Button> : null}
            {!identityOptions.local_login_enabled && !identityOptions.ldap_enabled && errorMessage
              ? <p className="pl-error" role="alert">{errorMessage}</p> : null}
            <div className="pl-auth-bottom">
              <span><KeyRound size={14} aria-hidden="true" />统一身份认证</span>
            </div>
          </section>
        </div>
        <footer className="pl-footer">
          <span>Linux 智能综合运维平台</span>
          <span><Layers size={13} aria-hidden="true" />资产 · 监控 · 自动化 · 治理</span>
        </footer>
      </div>
      <Modal title={help === 'password' ? '重置密码' : '登录帮助'} open={help !== undefined} onCancel={() => setHelp(undefined)}
        getContainer={false} width={400} closable={false}
        footer={<Button type="primary" onClick={() => setHelp(undefined)}>关闭</Button>}>
        {help === 'password' ? <p className="pl-help-text">{loginMethod === 'ldap'
          ? 'LDAP / AD 密码由组织的身份系统管理，请通过组织的密码重置流程处理。'
          : '向平台管理员提供用户名并申请重置。收到临时密码后登录，并按提示设置新密码。'}</p>
          : <p className="pl-help-text">账号未开通、MFA 验证器丢失或统一身份登录异常时，请通过组织的支持渠道提交工单，并提供用户名和报错信息。</p>}
        {publicSupportUrl(identityOptions.support_url) ? <Button type="link" icon={<ExternalLink size={15} />}
          href={publicSupportUrl(identityOptions.support_url)} target="_blank" rel="noopener noreferrer">打开支持渠道</Button>
          : <p className="pl-help-text">请在公司服务台提交账号支持工单。无法访问服务台时，由直属负责人协助联系平台管理员。</p>}
      </Modal>
      {identityMfa ? <IdentityMfaGate onAuthenticated={(user) => {
        clearIdentityFlow(); onAuthenticated(user);
      }} onCancel={clearIdentityFlow} /> : null}
      <Modal title="首次绑定 MFA" open={enrollmentSetup !== null} footer={null}
        onCancel={() => { if (!loadingRef.current) { setEnrollmentSetup(null); setEnrollmentError(''); } }}
        closable={!loading} maskClosable={!loading} keyboard={!loading} destroyOnHidden>
        {enrollmentSetup ? <>
          <Alert type="warning" showIcon message="管理员已启用强制 MFA，请先完成扫码绑定后再登录。" />
          <div style={{ display: 'flex', justifyContent: 'center', padding: '20px 0 12px' }}>
            <QRCode type="svg" value={enrollmentSetup.otpauth_uri} size={220} aria-label="MFA 二维码" />
          </div>
          <details style={{ marginBottom: 16 }}>
            <summary style={{ cursor: 'pointer', color: '#1677ff' }}>无法扫码时手动绑定</summary>
            <Descriptions column={1} size="small" style={{ marginTop: 12 }} items={[
              { key: 'secret', label: '绑定密钥', children: <code>{enrollmentSetup.secret}</code> },
              { key: 'uri', label: '绑定地址', children: <code style={{ wordBreak: 'break-all' }}>{enrollmentSetup.otpauth_uri}</code> },
            ]} />
          </details>
          {enrollmentError ? <Alert type="error" showIcon message={enrollmentError} style={{ marginBottom: 16 }} /> : null}
          <Form layout="vertical" onFinish={async ({ code }: { code: string }) => {
            if (loadingRef.current) return;
            loadingRef.current = true;
            setLoading(true);
            setEnrollmentError('');
            try {
              const result = await confirmMfaEnrollment(enrollmentSetup.enrollment_token, code);
              setEnrollmentSetup(null);
              setEnrollmentRecoveryCodes(result.recovery_codes);
            } catch (confirmError) {
              setEnrollmentError(confirmError instanceof Error ? confirmError.message : 'MFA 验证失败');
            } finally { loadingRef.current = false; setLoading(false); }
          }}>
            <Form.Item name="code" label="验证器验证码" rules={[{ required: true, pattern: /^\d{6}$/, message: '请输入 6 位数字验证码' }]}>
              <Input autoComplete="one-time-code" inputMode="numeric" maxLength={6} disabled={loading} />
            </Form.Item>
            <Button block type="primary" htmlType="submit" loading={loading}>确认绑定</Button>
          </Form>
        </> : null}
      </Modal>
      <Modal title="MFA 已绑定" open={enrollmentRecoveryCodes !== null}
        footer={<Button type="primary" onClick={() => { setEnrollmentRecoveryCodes(null); form.resetFields(); }}>返回登录</Button>}
        closable={false}>
        <Alert type="warning" showIcon message="恢复码只显示这一次，请安全保存。" />
        <pre className="mfa-recovery-codes">{enrollmentRecoveryCodes?.join('\n')}</pre>
      </Modal>
    </main>
  );
}
