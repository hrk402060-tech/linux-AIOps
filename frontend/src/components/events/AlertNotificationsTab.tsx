import { useLayoutEffect, useState } from 'react';
import { Alert, Button, Skeleton } from 'antd';
import { RefreshCw, RotateCcw } from 'lucide-react';
import type { AuthUser } from '../../api/auth';
import { getAlertNotificationConfig } from '../../api/alertNotifications';
import { canAccessPage } from '../../utils/pageAccess';
import { keyOf } from '../../hooks/resourceStore';
import { useViewVisible } from '../../hooks/useResource';
import { ResourceFailure } from '../ResourceFailure';
import { useSettingsDraft } from '../settings/useSettingsDraft';
import { AlertNotificationConfigForm } from './AlertNotificationConfigForm';
import { AlertNotificationHistory } from './AlertNotificationHistory';
import './AlertNotifications.css';

type Viewer = Pick<AuthUser, 'role'> & Partial<AuthUser>;
export function AlertNotificationsTab({ currentUser }: { currentUser: Viewer }) {
  const visible = useViewVisible();
  if (!canAccessPage(currentUser, 'alerts') || currentUser.enabled === false) return null;
  const scope = keyOf([currentUser.id, currentUser.role, currentUser.access_revision,
    currentUser.asset_scope, currentUser.permissions]);
  return <NotificationChannel key={scope} currentUser={currentUser} visible={visible} />;
}

function NotificationChannel({ currentUser, visible }: { currentUser: Viewer; visible: boolean }) {
  const [historyRevision, setHistoryRevision] = useState(0);
  return <div className="alert-notifications-tab">
    {visible && <Configuration writable={currentUser.role === 'admin'}
      onChange={() => setHistoryRevision(value => value + 1)} />}
    <AlertNotificationHistory currentUser={currentUser} refreshVersion={historyRevision} />
  </div>;
}

function Configuration({ writable, onChange }: { writable: boolean; onChange: () => void }) {
  const settings = useSettingsDraft(['alert-notification-config'], getAlertNotificationConfig);
  const removed = settings.error && 'status' in settings.error && [404, 410].includes(Number(settings.error.status));
  const { discard, source } = settings;
  useLayoutEffect(() => { if (removed && source) discard(); }, [removed, source, discard]);
  const config = removed ? undefined : source;
  const conflict = !!config && !!settings.data && keyOf([config]) !== keyOf([settings.data]);
  const [draftVersion, setDraftVersion] = useState(0);
  return <div>
    <ResourceFailure title="通知配置" {...settings} retained={!!config} />
    {settings.loading && !config && <Skeleton active title={false} paragraph={{ rows: 3 }} />}
    {conflict && <Alert showIcon type="warning" message="通知配置已在其他位置更新，已保留当前草稿"
      action={<Button icon={<RotateCcw size={15} />} disabled={!!settings.error || settings.refreshing}
        onClick={() => { settings.discard(); setDraftVersion(value => value + 1); }}>放弃草稿并加载最新配置</Button>} />}
    {config && <AlertNotificationConfigForm key={draftVersion} config={config} writable={writable}
      onEdit={settings.edit} saveBlocked={!settings.data || !!settings.error || settings.refreshing || conflict}
      tools={<Button title="刷新通知配置" aria-label="刷新通知配置" icon={<RefreshCw size={16} />}
        loading={settings.refreshing} disabled={settings.loading} onClick={() => void settings.refresh()} />}
      onSaved={next => { settings.saved(next); onChange(); }} />}
  </div>;
}
