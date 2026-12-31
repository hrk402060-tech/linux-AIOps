import { useState } from 'react';
import { Alert, Button, Space, Table, Tabs } from 'antd';
import { Plus, Save } from 'lucide-react';
import { FeatureAccessEditor, type AccessEdit } from '../components/FeatureAccessEditor';
import { useSettingsDraft } from '../components/settings/useSettingsDraft';
import type { AccessPolicy } from '../api/accessPolicy';
import type { AuthUser } from '../api/auth';
import { useResource } from '../hooks/useResource';
import { read, request, useSubmit } from './request';
import { Failure, Panel } from './Panel';

function update(policy: AccessPolicy, { kind, value }: AccessEdit) {
  if (kind === 'user') return { ...policy, users: [...policy.users.filter(row => row.user_id !== value.user_id), value] };
  if (kind === 'role') return { ...policy, roles: [...policy.roles.filter(row => row.id !== value.id), value] };
  return { ...policy, groups: [...policy.groups.filter(row => row.id !== value.id), value] };
}
function newId() {
  return Array.from(crypto.getRandomValues(new Uint8Array(12)), num => num.toString(16).padStart(2, '0')).join('');
}
export function Grants() {
  const query = useSettingsDraft(['auth', 'policy'], read<AccessPolicy>('auth/access-policy'));
  const users = useResource(['auth', 'users'], read<AuthUser[]>('auth/users'), { volatile: true });
  const action = useSubmit();
  const [draft, setDraft] = useState<AccessPolicy>();
  const [edit, setEdit] = useState<AccessEdit>();
  const [saved, setSaved] = useState(false);
  const policy = query.denied ? undefined : draft ?? query.data;
  const locked = !query.canSubmit || !users.data || !!users.error || action.pending || !policy?.revision;
  const discard = () => { setDraft(undefined); setEdit(undefined); query.discard(); };
  const save = () => {
    if (!draft || locked) return;
    const { roles, groups, users, revision } = draft;
    void action.submit(signal => request<AccessPolicy>('auth/access-policy', 'PUT', { roles, groups, users }, signal, revision),
      result => { query.saved(result); discard(); setSaved(true); }, query.refresh);
  };
  const open = (value: AccessEdit) => { query.edit(); setEdit(value); setSaved(false); };
  return <Panel title="功能授权" query={query} tools={<>
    {draft && <Button disabled={action.pending} onClick={discard}>放弃草稿</Button>}
    <Button type="primary" icon={<Save size={16} />} loading={action.pending} disabled={locked || !draft}
      onClick={save}>保存授权</Button>
  </>}>
    <Failure error={action.error} />
    {saved && <Alert type="success" message="授权已保存" />}
    {users.error && <Alert type="error" message="用户列表不可用" action={<Button onClick={users.refresh}>重试</Button>} />}
    {query.conflict && <Alert type="warning" message="权限已变化，放弃当前草稿后可读取最新授权。" />}
    {policy && users.data && <>
      <GrantTables users={users.data} policy={policy} open={open} locked={locked} />
      {edit && <FeatureAccessEditor edit={edit} policy={policy} onApply={change => { setDraft(update(policy, change)); setEdit(undefined); }}
        onCancel={() => { setEdit(undefined); if (!draft) query.discard(); }} />}
    </>}
  </Panel>;
}

function GrantTables({ users, policy, open, locked }: {
  users: AuthUser[]; policy: AccessPolicy; open: (change: AccessEdit) => void; locked: boolean;
}) {
  const edit = (row: AuthUser) => open({ kind: 'user', username: row.username, readOnly: row.role === 'auditor',
    value: policy.users.find(user => user.user_id === row.id) ??
      { user_id: row.id, group_ids: [], role_ids: [], permissions: [] } });
  return <Tabs items={[
    { key: 'users', label: '用户授权', children: <Table rowKey="id" dataSource={users.filter(user => user.role !== 'admin')}
      columns={[{ title: '用户名', dataIndex: 'username' }, { title: '显示名称', dataIndex: 'display_name' },
        { title: '已授权功能', render: (_, user) => policy.catalog.filter(item =>
          user.permissions?.some(value => value.startsWith(`${item.page}:`))).map(item => item.label).join('、') || '无' },
        { title: '操作', render: (_, user) => <Button disabled={locked} onClick={() => edit(user)}>配置权限</Button> }]} /> },
    { key: 'roles', label: '角色', children: <Space direction="vertical" style={{ width: '100%' }}>
      <Button disabled={locked} icon={<Plus size={16} />} onClick={() => open({ kind: 'role',
        value: { id: newId(), permissions: [], name: '' } })}>新建角色</Button>
      <Table rowKey="id" dataSource={policy.roles} columns={[{ title: '角色名称', dataIndex: 'name' },
        { title: '权限数', render: (_, row) => row.permissions.length },
        { title: '操作', render: (_, value) => <Button disabled={locked} onClick={() => open({ kind: 'role', value })}>编辑</Button> }]} />
    </Space> },
    { key: 'groups', label: '用户组', children: <Space direction="vertical" style={{ width: '100%' }}>
      <Button disabled={locked} icon={<Plus size={16} />} onClick={() => open({ kind: 'group',
        value: { id: newId(), role_ids: [], name: '' } })}>新建用户组</Button>
      <Table rowKey="id" dataSource={policy.groups} columns={[{ title: '用户组名称', dataIndex: 'name' },
        { title: '角色', render: (_, row) => policy.roles.filter(role => row.role_ids.includes(role.id)).map(r => r.name).join('、') || '无' },
        { title: '操作', render: (_, value) => <Button disabled={locked} onClick={() => open({ kind: 'group', value })}>编辑</Button> }]} />
    </Space> },
  ]} />;
}
