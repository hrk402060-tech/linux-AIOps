import { useState } from 'react';
import { Alert, Button, Descriptions, Empty, Skeleton, Tag } from 'antd';
import { Activity, ClipboardList, DatabaseBackup, KeyRound, Layers, Settings2, ShieldCheck, UsersRound } from 'lucide-react';
import type { AuthUser } from '../api/auth';
import { BrandMark } from '../components/BrandMark';
import { useResource } from '../hooks/useResource';
import { resourceGeneration } from '../hooks/resourceStore';
import { Gate, Logout, type SetUser, useSession } from './Session';
import { read } from './request';
import { Panel, date } from './Panel';
import { Settings, useBasicSettings, usePreferences } from './Settings';
import { Backups, Audit } from './History';
import { Users } from './Users';
import { Catalog } from './Catalog';
import { Grants } from './Grants';

const sections = [
  ['system:read', '平台状态', Activity], ['cmdb:read', '业务目录', Layers],
  ['users', '用户管理', UsersRound], ['permissions', '功能授权', ShieldCheck],
  ['audit-log:read', '审计日志', ClipboardList], ['backup', '数据备份', DatabaseBackup],
  ['settings', '平台设置', Settings2],
] as const;
export const roles = { admin: '管理员', operator: '运维员', auditor: '审计员' };

export function Management() {
  const session = useSession();
  if (session.failed) return <main className="gate"><Alert type="error" message="无法确认当前会话"
    action={<Button onClick={session.retry}>重新连接</Button>} /></main>;
  if (session.user === undefined) return <main className="gate"><section><Skeleton active /></section></main>;
  if (!session.user || session.user.must_change_password) {
    return <Gate key={resourceGeneration()} forced={!!session.user} change={session.change} />;
  }
  const Shell = session.user.role === 'admin' ? AdminWorkspace : MemberWorkspace;
  return <Shell key={resourceGeneration()} user={session.user} change={session.change} />;
}

type Props = { user: AuthUser; change: SetUser };
function AdminWorkspace(props: Props) {
  const query = useBasicSettings();
  return <Workspace {...props} settings={query} platform={query.data?.basic.platform_name} />;
}
function MemberWorkspace(props: Props) {
  const preferences = usePreferences();
  return <Workspace {...props} platform={preferences?.platform_name} />;
}

function Workspace({ user, change, settings, platform = 'Linux 智能综合运维平台' }: Props & {
  settings?: ReturnType<typeof useBasicSettings>; platform?: string;
}) {
  const admin = user.role === 'admin';
  const visible = sections.filter(([key]) => admin || (key.includes(':') && user.permissions?.includes(key)));
  const [page, navigate] = useState<string | undefined>(visible[0]?.[0]);
  const [edit, setEdit] = useState(false);
  if (edit) return <Gate change={change} cancel={() => setEdit(false)} />;
  return <div className="console">
    <header>
      <div className="brand"><BrandMark /><strong>{platform}</strong></div>
      <span className="account">{user.display_name || user.username}</span><Tag>{roles[user.role]}</Tag>
      <Button type="text" icon={<KeyRound size={16} />} onClick={() => setEdit(true)}>修改密码</Button>
      <Logout change={change} />
    </header>
    <nav aria-label="管理导航">
      <strong>管理中心</strong>
      {visible.map(([key, label, Icon]) => <button key={key} aria-current={key === page ? 'page' : undefined}
        onClick={() => navigate(key)}><Icon size={18} />{label}</button>)}
    </nav>
    <main key={page}>
      {page === 'system:read' && <Status />}
      {page === 'cmdb:read' && <Catalog admin={admin} writable={admin || !!user.permissions?.includes('cmdb:write')} />}
      {page === 'audit-log:read' && <Audit />}
      {settings && page === 'settings' && <Settings query={settings} />}
      {admin && page === 'backup' && <Backups />}
      {admin && page === 'users' && <Users self={user.id} />}
      {admin && page === 'permissions' && <Grants />}
      {!page && <Empty description="暂无管理权限" />}
    </main>
  </div>;
}

interface StatusData { status: 'healthy' | 'degraded'; database: string; schema_revision: string | null; checked_at: string }
function Status() {
  const query = useResource(['system', 'status'], read<StatusData>('system/status'), { pollMs: 30_000, maxAgeMs: 60_000 });
  const data = query.data;
  return <Panel title="平台状态" query={query}>
    {data && <Descriptions column={1} bordered>
      <Descriptions.Item label="管理服务"><Tag color={data.status === 'healthy' ? 'green' : 'orange'}>
        {data.status === 'healthy' ? '运行正常' : '服务降级'}</Tag></Descriptions.Item>
      <Descriptions.Item label="数据库">{data.database === 'ok' ? '连接正常' : '连接异常'}</Descriptions.Item>
      <Descriptions.Item label="数据库版本">{data.schema_revision ?? '未知'}</Descriptions.Item>
      <Descriptions.Item label="检查时间">{date(data.checked_at)}</Descriptions.Item>
    </Descriptions>}
  </Panel>;
}
