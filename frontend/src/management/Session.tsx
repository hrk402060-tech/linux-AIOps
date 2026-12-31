import { useCallback, useEffect, useState } from 'react';
import { Alert, Button, Form, Input } from 'antd';
import { KeyRound, LogIn, LogOut, UserRound } from 'lucide-react';
import type { AuthUser } from '../api/auth';
import { BrandMark } from '../components/BrandMark';
import { validatePassword, PASSWORD_POLICY_MESSAGE } from '../passwordPolicy';
import { keyOf, resetResources } from '../hooks/resourceStore';
import { request, useSubmit } from './request';

export type SetUser = (user: AuthUser | null) => void;
export function useSession() {
  const [user, setUser] = useState<AuthUser | null>();
  const [failed, setFailed] = useState(false);
  const [attempt, retry] = useState(0);
  const change = useCallback((next: AuthUser | null) => {
    resetResources();
    setUser(next?.enabled ? next : null);
    setFailed(false);
  }, []);
  useEffect(() => {
    let pending: AbortController | undefined;
    const refresh = async () => {
      if (user === null || pending || document.hidden) return;
      const control = pending = new AbortController();
      try {
        const next = await request<AuthUser>('auth/me', 'GET', undefined, control.signal);
        if (!control.signal.aborted && keyOf([next]) !== keyOf([user])) change(next);
      } catch (error) {
        if (control.signal.aborted) return;
        if (error instanceof Error && 'status' in error && error.status === 401) return;
        change(null); setFailed(true);
      } finally { pending = undefined; }
    };
    const expire = () => { pending?.abort(); change(null); };
    if (user === undefined) void refresh();
    const timer = window.setInterval(refresh, 30_000);
    window.addEventListener('sentinel:session-expired', expire);
    window.addEventListener('focus', refresh);
    window.addEventListener('online', refresh);
    document.addEventListener('visibilitychange', refresh);
    return () => {
      pending?.abort(); window.clearInterval(timer);
      window.removeEventListener('sentinel:session-expired', expire);
      window.removeEventListener('focus', refresh);
      window.removeEventListener('online', refresh);
      document.removeEventListener('visibilitychange', refresh);
    };
  }, [user, change, attempt]);
  return { user, change, failed, retry: () => { setUser(undefined); setFailed(false); retry(n => n + 1); } };
}

export function Logout({ change }: { change: SetUser }) {
  const action = useSubmit();
  return <>
    {action.error && <span role="alert">{action.error}</span>}
    <Button type="text" aria-label="退出登录" loading={action.pending} icon={<LogOut size={16} />}
      onClick={() => void action.submit(signal => request('auth/logout', 'POST', undefined, signal), () => change(null))}>
      退出登录
    </Button>
  </>;
}

interface Credentials { username: string; password: string; current_password: string; new_password: string }
export function Gate({ change, forced, cancel }: { change: SetUser; forced?: boolean; cancel?: () => void }) {
  const updating = forced || !!cancel;
  const action = useSubmit();
  const submit = (values: Credentials) => {
    const payload = updating ? { current_password: values.current_password, new_password: values.new_password }
      : { username: values.username.trim(), password: values.password };
    void action.submit(signal => request<AuthUser>(updating ? 'auth/change-password' : 'auth/login',
      'POST', payload, signal), change);
  };
  return <main className="gate"><section>
    <div className="brand"><BrandMark />Linux 智能综合运维平台</div>
    <h1>{forced ? '首次登录修改密码' : updating ? '修改密码' : '登录管理中心'}</h1>
    {action.error && <Alert type="error" showIcon message={action.error} />}
    <Form<Credentials> layout="vertical" onFinish={submit} disabled={action.pending}>
      {!updating && <Form.Item name="username" label="用户名" rules={[{ required: true, whitespace: true }]}>
        <Input prefix={<UserRound size={16} />} autoComplete="username" maxLength={64} />
      </Form.Item>}
      <Form.Item name={updating ? 'current_password' : 'password'} label={updating ? '当前密码' : '密码'}
        rules={[{ required: true, min: 8, message: '请输入至少 8 位密码' }]}>
        <Input.Password prefix={<KeyRound size={16} />} autoComplete="current-password" maxLength={128} />
      </Form.Item>
      {updating && <NewPassword />}
      <Button block type="primary" htmlType="submit" icon={<LogIn size={16} />} loading={action.pending}
        aria-label={updating ? '修改密码并进入' : '登录'}>{updating ? '修改密码并进入' : '登录'}</Button>
    </Form>
    {forced && <Logout change={change} />}
    {cancel && <Button type="text" onClick={cancel} disabled={action.pending}>取消</Button>}
  </section></main>;
}

function NewPassword() {
  return <>
    <Form.Item name="new_password" label="新密码" extra={PASSWORD_POLICY_MESSAGE}
      rules={[{ required: true }, { validator: validatePassword }]}>
      <Input.Password autoComplete="new-password" maxLength={128} />
    </Form.Item>
    <Form.Item name="confirmation" label="确认新密码" dependencies={['new_password']} rules={[{ required: true },
      ({ getFieldValue }) => ({ validator: (_, value) => value === getFieldValue('new_password')
        ? Promise.resolve() : Promise.reject(new Error('两次密码不一致')) })]}>
      <Input.Password autoComplete="new-password" maxLength={128} />
    </Form.Item>
  </>;
}
