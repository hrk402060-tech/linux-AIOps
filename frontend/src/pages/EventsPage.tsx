import { useEffect, useState } from 'react';
import { Button, Tabs, Tooltip } from 'antd';
import { ArrowLeft, ClockArrowUp, ShieldCheck } from 'lucide-react';
import { getDiagnosticGrants } from '../api/diagnostics';
import type { AuthUser } from '../api/auth';
import type { ExternalAlert } from '../api/externalAlerts';
import { ActiveEventsTab } from '../components/events/ActiveEventsTab';
import { AlertConnectorsTab } from '../components/events/AlertConnectorsTab';
import { ExternalAlertsTab } from '../components/events/ExternalAlertsTab';
import { AlertNotificationsTab } from '../components/events/AlertNotificationsTab';
import { DiagnosticGrantsTab } from '../components/events/DiagnosticGrantsTab';

type EventsPageProps = {
  currentUser: AuthUser;
  onOpenTerminal?: (assetId: string) => void;
  onOpenIncidents?: () => void;
  initialAssetId?: string;
  initialAlertId?: string;
  initialTab?: 'activity' | 'external';
};
type ConfigurationTab = 'notifications' | 'diagnostic-grants';

function RenewalReminder({ assetId, onOpen }: { assetId?: string; onOpen: () => void }) {
  const [count, setCount] = useState<number | null>(null);
  useEffect(() => {
    let active = true;
    const refresh = async () => {
      try {
        const page = await getDiagnosticGrants(0, assetId, true, 1);
        if (active) setCount(page.total);
      } catch {
        if (active) setCount(null);
      }
    };
    void refresh();
    const timer = window.setInterval(refresh, 60_000);
    return () => { active = false; window.clearInterval(timer); };
  }, [assetId]);
  return count ? <Button icon={<ClockArrowUp size={16} />} onClick={onOpen}>
    Kubernetes 授权待续期 {count}
  </Button> : null;
}

export function EventsPage(props: EventsPageProps) {
  return <EventsContent key={JSON.stringify([props.currentUser.id, props.currentUser.role,
    props.initialAssetId, props.initialAlertId, props.initialTab])} {...props} />;
}

function EventsContent({ currentUser, onOpenTerminal, onOpenIncidents, initialAssetId, initialAlertId, initialTab = 'activity' }: EventsPageProps) {
  const [activeTab, setActiveTab] = useState<string>(initialTab);
  const [renewalDue, setRenewalDue] = useState(false);
  const [configurationAlert, setConfigurationAlert] = useState<Pick<ExternalAlert, 'id' | 'asset_id'> | null>(null);
  const openConfiguration = (tab: ConfigurationTab, alert: ExternalAlert) => {
    if (currentUser.role !== 'admin') return;
    setRenewalDue(false);
    setConfigurationAlert({ id: alert.id, asset_id: alert.asset_id });
    setActiveTab(tab);
  };
  const assetId = configurationAlert?.asset_id ?? initialAssetId;
  const alertId = configurationAlert?.id ?? initialAlertId;
  return <section className="events-page">
    <div className="page-heading" style={{ flexWrap: 'wrap', alignItems: 'center', gap: 12 }}>
      <div><h1>告警与智能预警</h1></div>
      <div style={{ display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 12 }}>
        {currentUser.role === 'admin' && activeTab === 'activity' && (
          <RenewalReminder assetId={initialAssetId} onOpen={() => {
            setConfigurationAlert(null); setRenewalDue(true); setActiveTab('diagnostic-grants');
          }} />
        )}
        <Tooltip title="外部告警仅允许只读接入，不会直接执行处置">
          <span className="events-readonly-badge" role="img" aria-label="外部告警只读接入"><ShieldCheck size={17} /></span>
        </Tooltip>
      </div>
    </div>
    {configurationAlert && ['notifications', 'diagnostic-grants'].includes(activeTab)
      ? <Button icon={<ArrowLeft size={16} />} onClick={() => setActiveTab('external')}>返回告警</Button> : null}
    <Tabs
      className="events-tabs"
      activeKey={activeTab}
      onChange={(next) => { setRenewalDue(false); setActiveTab(next); }}
      destroyOnHidden
      items={[
        { key: 'activity', label: '活动告警', children: <ActiveEventsTab currentUser={currentUser} initialAssetId={initialAssetId} /> },
        { key: 'external', label: '外部告警研判', children: <ExternalAlertsTab currentUser={currentUser} initialAssetId={assetId} initialAlertId={alertId} onOpenTerminal={onOpenTerminal} onOpenIncidents={onOpenIncidents} onOpenConfiguration={openConfiguration} /> },
        { key: 'connectors', label: '接入连接器', children: <AlertConnectorsTab currentUser={currentUser} /> },
        { key: 'notifications', label: '管理员通知', children: <AlertNotificationsTab currentUser={currentUser} /> },
        { key: 'diagnostic-grants', label: '只读诊断授权', children: <DiagnosticGrantsTab key={assetId} currentUser={currentUser} initialAssetId={assetId} initialRenewalDue={renewalDue} /> },
      ]}
    />
  </section>;
}
