import { useState } from 'react';
import { Button, Form, Input, Modal, Popconfirm, Select, Space, Switch, Table, Tag } from 'antd';
import { UserPlus } from 'lucide-react';
import type { AuthUser, AuthSession, AuthSessionPage } from '../api/auth';
import { useResource } from '../hooks/useResource';
import { usePagedResource } from '../hooks/usePagedResource';
import { validatePassword, PASSWORD_POLICY_MESSAGE } from '../passwordPolicy';
import { date, Failure, Panel } from './Panel';
import { read, request, useSubmit } from './request';

const roles = { admin: '管理员', operator: '运维员', auditor: '审计员' };
const path = (id: string) => `auth/users/${encodeURIComponent(id)}` as const;
type Dialog = { mode: 'new' } | { mode: 'edit' | 'password' | 'sessions'; user: AuthUser };

export function Users({ self }: { self: string }) {
  const users = useResource(['auth', 'users'], read<AuthUser[]>('auth/users'), { volatile: true, staleMs: 0 });
  const [dialog, open] = useState<Dialog>();
  const action = useSubmit();
  const close = () => open(undefined);
  const locked = !users.data || !!users.error || users.refreshing || action.pending;
  return <Panel title="用户管理" query={users} tools={<Button icon={<UserPlus size={16} />} type="primary"
    disabled={locked} onClick={() => open({ mode: 'new' })}>新建用户</Button>}>
    <Failure error={action.error} />
    {users.data && <Table<AuthUser> rowKey="id" dataSource={users.data} scroll={{ x: 820 }} columns={[
      { title: '用户名', dataIndex: 'username' }, { title: '显示名称', dataIndex: 'display_name' },
      { title: '角色', render: (_, user) => roles[user.role] },
      { title: '状态', render: (_, user) => <Tag color={user.enabled ? 'green' : 'default'}>
        {user.enabled ? user.must_change_password ? '待改密' : '启用' : '停用'}</Tag> },
      { title: '最近登录', dataIndex: 'last_login_at', render: date },
      { title: '操作', render: (_, user) => <Space size={0} wrap>
        {user.id !== self && <>
          <Button type="link" disabled={locked} onClick={() => open({ mode: 'edit', user })}>编辑</Button>
          <Button type="link" disabled={locked} onClick={() => open({ mode: 'password', user })}>重置密码</Button>
          {user.locked_until && Date.parse(user.locked_until) > Date.now() &&
            <Popconfirm title={`解除 ${user.username} 登录锁定？`} onConfirm={() => action.submit(
              signal => request(`${path(user.id)}/unlock`, 'POST', undefined, signal), close)}>
              <Button type="link" disabled={locked}>解锁</Button>
            </Popconfirm>}
        </>}
        <Button type="link" disabled={locked} onClick={() => open({ mode: 'sessions', user })}>活动会话</Button>
      </Space> },
    ]} />}
    {users.data && dialog && (dialog.mode === 'sessions'
      ? <Sessions user={dialog.user} close={close} self={self} /> : <Account dialog={dialog} close={close} />)}
  </Panel>;
}

function Account({ dialog, close }: { dialog: Dialog; close: () => void }) {
  const action = useSubmit();
  const [form] = Form.useForm();
  const adding = dialog.mode === 'new';
  const editing = dialog.mode === 'edit';
  const title = adding ? '新建用户' : `${editing ? '编辑用户' : '重置密码'} · ${dialog.user.username}`;
  const submit = (values: object) => {
    const route = adding ? 'auth/users' : `${path(dialog.user.id)}${editing ? '' : '/reset-password'}` as const;
    const payload = editing ? values : { ...values, must_change_password: true };
    void action.submit(signal => request(route, editing ? 'PATCH' : 'POST', payload, signal), close);
  };
  return <Modal open title={title} okText="保存" onOk={form.submit} confirmLoading={action.pending}
    onCancel={() => { if (!action.pending) close(); }}>
    <Failure error={action.error} />
    <Form layout="vertical" form={form} initialValues={editing ? dialog.user : { role: 'operator' }}
      onFinish={submit} disabled={action.pending}>
      {adding && <Form.Item name="username" label="用户名" rules={[{ required: true, pattern: /^[\w.-]{3,64}$/,
        message: '请输入 3 至 64 位字母、数字、点、下划线或短横线' }]}><Input maxLength={64} /></Form.Item>}
      {(adding || editing) && <>
        <Form.Item name="display_name" label="显示名称"><Input maxLength={120} /></Form.Item>
        <Form.Item name="role" label="角色" rules={[{ required: true }]}>
          <Select options={Object.entries(roles).map(([value, label]) => ({ value, label }))} />
        </Form.Item>
      </>}
      {editing ? <Form.Item name="enabled" label="启用账号" valuePropName="checked" extra="保存后将撤销该用户的现有会话。">
        <Switch />
      </Form.Item> : <Form.Item name="password" label="临时密码" extra={`${PASSWORD_POLICY_MESSAGE}，首次登录须修改。`}
        rules={[{ required: true }, { validator: validatePassword }]}>
        <Input.Password maxLength={128} autoComplete="new-password" />
      </Form.Item>}
    </Form>
  </Modal>;
}

function Sessions({ user, close, self }: { user: AuthUser; close: () => void; self: string }) {
  const query = usePagedResource(['auth', 'sessions', user.id], (page, signal) =>
    read<AuthSessionPage>(`auth/sessions/page?user_id=${encodeURIComponent(user.id)}&offset=${(page - 1) * 20}&limit=20`)(signal),
  { staleMs: 0, maxAgeMs: 30_000 });
  const action = useSubmit();
  const revoke = (id?: string) => action.submit(signal =>
    request(`${path(user.id)}/${id ? `sessions/${encodeURIComponent(id)}/revoke` : 'revoke-sessions'}`,
      'POST', undefined, signal), () => query.setPage(1));
  return <Modal open width={760} footer={null} onCancel={close}>
    <Panel title={`${user.username} · 活动会话`} query={query} tools={user.id !== self &&
      <Popconfirm title="撤销该用户的所有活动会话？" onConfirm={() => revoke()}>
        <Button danger disabled={action.pending || !query.data?.total}>全部撤销</Button>
      </Popconfirm>}>
      <Failure error={action.error} />
      {query.data && <Table<AuthSession> rowKey="id" dataSource={query.data.items} pagination={{ pageSize: 20,
        current: query.page, total: query.data.total, showSizeChanger: false, onChange: query.setPage }} columns={[
        { title: '登录地址', dataIndex: 'client_ip' }, { title: '登录时间', dataIndex: 'created_at', render: date },
        { title: '最近活动', dataIndex: 'last_used_at', render: date },
        { title: '操作', render: (_, item) => item.is_current ? '当前会话' :
          <Popconfirm title="撤销此会话？" onConfirm={() => revoke(item.id)}>
            <Button disabled={action.pending} danger>撤销</Button>
          </Popconfirm> },
      ]} />}
    </Panel>
  </Modal>;
}
