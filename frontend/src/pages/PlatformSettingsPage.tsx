import { useId, useLayoutEffect, useState } from 'react';
import { Alert, Button, Modal, Skeleton, Tabs } from 'antd';
import { ArrowLeft, Bell, Bot, Database, KeyRound, Link2, RefreshCw, Settings2, ShieldCheck, Workflow } from 'lucide-react';
import type { AuthUser } from '../api/auth';
import { getPlatformSettings, type PlatformSettingsResponse } from '../api/system';
import { ResourceFailure } from '../components/ResourceFailure';
import { useResource } from '../hooks/useResource';
import { resourceGeneration, updateResource } from '../hooks/resourceStore';
import { AuthPolicyPanel } from '../components/AuthPolicyPanel';
import { AISettingsPanel } from '../components/AISettingsPanel';
import { CategorySettingsForm } from '../components/settings/CategorySettingsForm';
import { IdentitySettingsPanel } from '../components/settings/IdentitySettingsPanel';
import { NotificationSettingsPanel } from '../components/settings/NotificationSettingsPanel';
import { StorageSettingsPanel } from '../components/settings/StorageSettingsPanel';
import { settingsCategories, type SettingsCategory } from '../components/settings/settingsCategories';
import { SettingsPanelContext, type ActiveSettingsPanel } from '../components/settings/useSettingsDraft';
import './platformSettings.css';

const icons = {
  basic: Settings2, connection: Link2, tasks: Workflow, notifications: Bell,
  authentication: KeyRound, security: ShieldCheck, ai: Bot, storage: Database,
};
type Props = { currentUser: AuthUser; onBack: () => void; initialCategory?: SettingsCategory };
type Destination = 'reload' | 'back' | { category: SettingsCategory; tab: string };

function ordinaryForm(category: SettingsCategory, tab: string) {
  if (category === 'security') return false;
  if (category === 'ai') return tab !== 'model';
  if (category === 'authentication') return tab === 'local';
  if (category === 'notifications') return tab === 'delivery';
  return true;
}

export function PlatformSettingsPage(props: Props) {
  if (props.currentUser.role !== 'admin') return <section className="platform-settings-page">
    <Alert type="error" showIcon message="仅管理员可以访问系统设置" />
    <Button onClick={props.onBack}>返回工作台</Button>
  </section>;
  return <AdminSettingsPage key={`${props.currentUser.id}:${props.currentUser.access_revision}`} {...props} />;
}

function AdminSettingsPage({ onBack, initialCategory = 'basic' }: Props) {
  const key = ['system', 'settings', useId()];
  const settings = useResource(key, getPlatformSettings, { volatile: true });
  const [scope] = useState(resourceGeneration);
  const [draftBase, setDraftBase] = useState<PlatformSettingsResponse | null>(null);
  const denied = scope !== resourceGeneration() || (settings.error && 'status' in settings.error
    && (settings.error.status === 401 || settings.error.status === 403));
  const [pending, setPending] = useState<Destination>();
  const [panel, setPanel] = useState<ActiveSettingsPanel>();
  const edited = !!draftBase || !!panel?.dirty;
  const [formEpoch, setFormEpoch] = useState(0);
  useLayoutEffect(() => {
    if (denied) setDraftBase(null);
    if (denied || !edited) setPending(undefined);
  }, [denied, edited]);
  const source = denied ? undefined : draftBase ?? settings.data;
  const [category, setCategory] = useState<SettingsCategory>(initialCategory);
  const selected = settingsCategories.find((entry) => entry.key === category) ?? settingsCategories[0];
  const [tab, setTab] = useState(selected.tabs[0][0]);
  const revisionKey = category === 'ai' ? 'ai_policy' : category === 'security' ? null : category;
  const latest = revisionKey && settings.data?.revisions?.[revisionKey];
  const newer = !!(draftBase && latest && revisionKey && settings.data?.settings[revisionKey]
    && draftBase.revisions?.[revisionKey] && draftBase.revisions[revisionKey] !== latest);
  const canReload = newer && !settings.refreshing && !settings.error;
  const navigate = (next: Destination, confirmed = false) => {
    if (denied) { if (next === 'back') onBack(); return; }
    if (typeof next === 'object' && next.category === category && ordinaryForm(category, tab) && ordinaryForm(category, next.tab)) {
      setTab(next.tab);
      return;
    }
    if (edited && !confirmed) { setPending(next); return; }
    if (next === 'reload' && !canReload) return;
    setPending(undefined);
    setDraftBase(null);
    if (next === 'back') onBack();
    else if (next === 'reload') setFormEpoch(value => value + 1);
    else { setCategory(next.category); setTab(next.tab); }
  };
  const changeCategory = (next: SettingsCategory) => {
    if (next !== category) navigate({ category: next, tab: settingsCategories.find(entry => entry.key === next)?.tabs[0][0] ?? '' });
  };
  const content = () => {
    if (denied) return null;
    if (category === 'security') return <AuthPolicyPanel />;
    if (category === 'ai' && tab === 'model') return <AISettingsPanel />;
    if (category === 'authentication' && tab !== 'local') return <IdentitySettingsPanel provider={tab === 'ldap' ? 'ldap' : 'oidc'} />;
    if (category === 'notifications' && tab !== 'delivery') return <NotificationSettingsPanel channel={tab === 'email' ? 'email' : 'webhook'} />;
    if (!source) return settings.loading ? <Skeleton active /> : null;
    return <>
      {newer && <Alert type="warning" showIcon message="此分类的设置已更新，当前草稿仍基于旧版本。"
        action={<Button disabled={!canReload} icon={<RefreshCw size={15} />} onClick={() => navigate('reload')}>载入最新设置</Button>} />}
      <CategorySettingsForm key={`${category}:${formEpoch}`} category={category} tab={tab} source={source}
        onEdit={() => setDraftBase(source)} onSaved={(value) => {
          updateResource(key, () => value);
          setDraftBase(null);
          setPending(undefined);
        }} />
      {category === 'storage' ? <StorageSettingsPanel tab={tab === 'cleanup' ? 'cleanup' : 'backup'} /> : null}
    </>;
  };
  return (
    <section className="platform-settings-page">
      <div className="page-heading">
        <div><h1>系统设置</h1><p className="page-subtitle">配置平台外观、连接、通知、认证与安全策略。</p></div>
        <div className="settings-header-actions">
          <Button icon={<ArrowLeft size={16} />} onClick={() => navigate('back')}>返回工作台</Button>
          <Button aria-label="刷新系统设置" icon={<RefreshCw size={16} />}
            loading={panel?.reading ?? (settings.loading || settings.refreshing)}
            onClick={() => void (panel?.refresh ?? settings.refresh)()} />
        </div>
      </div>
      <ResourceFailure title="系统设置" {...settings} retained={!!source} />
      <div className="platform-settings-layout">
        <nav className="platform-settings-categories" aria-label="设置分类">
          {settingsCategories.map((entry) => {
            const Icon = icons[entry.key];
            return <button key={entry.key} type="button" aria-current={entry.key === category ? 'page' : undefined}
              className={entry.key === category ? 'is-active' : ''} onClick={() => changeCategory(entry.key)}>
              <Icon size={17} /><span>{entry.label}</span>
            </button>;
          })}
        </nav>
        <section className="platform-settings-main" aria-label={selected.label}>
          <h2>{selected.label}</h2>
          <Tabs activeKey={tab} onChange={next => navigate({ category, tab: next })}
            items={selected.tabs.map(([key, label]) => ({ key, label }))} />
          <div className="settings-tab-body">
            <SettingsPanelContext.Provider value={setPanel}>{content()}</SettingsPanelContext.Provider>
          </div>
        </section>
      </div>
      {!denied && pending && <Modal title="放弃未保存的设置？" open
        okText={pending === 'reload' ? '放弃草稿并载入' : '放弃草稿并离开'} cancelText="继续编辑"
        okButtonProps={{ danger: true, disabled: pending === 'reload' && !canReload }}
        onOk={() => navigate(pending, true)} onCancel={() => setPending(undefined)}>
        <p>{pending === 'reload' ? '将载入最新设置，当前草稿会被替换。' : `离开后，“${selected.label}”中的修改将丢失。`}</p>
      </Modal>}
    </section>
  );
}
