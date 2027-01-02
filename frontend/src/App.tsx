import { useCallback, useEffect, useState } from 'react';
import { Button, notification, Skeleton } from 'antd';
import { SquareTerminal } from 'lucide-react';

import { logout } from './api/auth';
import { useCurrentUser } from './hooks/useCurrentUser';
import { usePagePosition } from './hooks/navigationData';
import { ResourceVisibility } from './hooks/useResource';
import { AccessGate } from './components/AccessGate';
import { MfaRecoveryDialog } from './components/MfaRecoveryDialog';
import { AppShell } from './components/AppShell';
import type { SearchTarget } from './components/GlobalSearch';
import type { IncidentTarget } from './hooks/useIncidentResources';
import { PasswordChangeGate } from './components/PasswordChangeGate';
import { CredentialsPage } from './pages/CredentialsPage';
import { AssetsPage } from './pages/AssetsPage';
import { KnowledgePage } from './pages/KnowledgePage';
import { ScanTasksPage } from './pages/ScanTasksPage';
import { VulnerabilitiesPage } from './pages/VulnerabilitiesPage';
import { DashboardPage } from './pages/DashboardPage';
import { DashboardPreviewPage } from './pages/DashboardPreviewPage';
import { ServerMonitoringPreviewPage } from './pages/ServerMonitoringPreviewPage';
import { AIAgentPage } from './pages/AIAgentPage';
import { ReportsPage } from './pages/ReportsPage';
import { deferredPage } from './components/deferredPage';
import { EventsPage } from './pages/EventsPage';
import { SecurityChecksPage } from './pages/SecurityChecksPage';
import { isSecurityCheckPage } from './types/security-check';
import { AuditLogPage } from './pages/AuditLogPage';
import { PatchesPage } from './pages/PatchesPage';
import { UserSecurityPage } from './pages/UserSecurityPage';
import { SystemStatusPage } from './pages/SystemStatusPage';
import { AutomationPage } from './pages/AutomationPage';
import { CmdbPage } from './pages/CmdbPage';
import { ObservabilityPage } from './pages/ObservabilityPage';
import { ProbesPage } from './pages/ProbesPage';
import { IncidentsPage } from './pages/IncidentsPage';
import { openTerminalTab } from './utils/terminalNavigation';
import { requestedPlatformPage, updateRequestedPlatformPage } from './utils/userDocsNavigation';
import { canAccessPage, firstAccessiblePage, permissionScope } from './utils/pageAccess';

const TerminalPage = deferredPage('SSH 远程', async () => (await import('./pages/TerminalPage')).TerminalPage);
const OperationsAssistantPage = deferredPage('AI 运维助手', async () => (await import('./pages/OperationsAssistantPage')).OperationsAssistantPage);
const KubernetesManagementPage = deferredPage('Kubernetes 管理', async () => (await import('./pages/KubernetesManagementPage')).KubernetesManagementPage);
const SystemPage = deferredPage('用户与授权', async () => (await import('./pages/SystemPage')).SystemPage);
const PlatformSettingsPage = deferredPage('系统设置', async () => (await import('./pages/PlatformSettingsPage')).PlatformSettingsPage);
const UserDocsPage = deferredPage('使用文档', async () => (await import('./pages/UserDocsPage')).UserDocsPage);

export type PageKey = 'dashboard' | 'server-monitoring' | 'cmdb' | 'terminal' | 'observability' | 'probes' | 'assets' | 'scans' | 'schedules' | 'baselines' | 'exposures' | 'credential-risks' | 'findings' | 'incidents' | 'reports' | 'audit-log' | 'patches' | 'credentials' | 'knowledge' | 'agent' | 'alerts' | 'system' | 'settings' | 'user-authorization' | 'automation' | 'ops-assistant' | 'user-security' | 'security-settings' | 'kubernetes-clusters';

type NavigationTarget = SearchTarget | { page: 'incidents'; incident: IncidentTarget };

export default function App() {
  const [monitorPreview, setMonitorPreview] = useState(() => import.meta.env.VITE_SERVER_MONITOR_PREVIEW === 'true'
    && new URLSearchParams(window.location.search).get('view') === 'server-monitoring-preview');
  const [requestedPage, setRequestedPage] = useState<PageKey>(() => requestedPlatformPage() ?? 'dashboard');
  const setPage = (target: PageKey) => {
    updateRequestedPlatformPage(target);
    setRequestedPage(target);
  };
  const [settingsReturnPage, setSettingsReturnPage] = useState<PageKey>('dashboard');
  const [findingAssetId, setFindingAssetId] = useState<string | null>(null);
  const [terminalAssetId, setTerminalAssetId] = useState<string | null>(null);
  const [searchTarget, setSearchTarget] = useState<NavigationTarget | null>(null);
  const [searchNavigationId, setSearchNavigationId] = useState(0);
  const [catalogTarget, setCatalogTarget] = useState<{ page: 'observability' | 'probes'; id: string; name: string }>();
  const [serviceProbeContext, setServiceProbeContext] = useState<{ serviceId: string; probe: { id: string; name: string } }>();
  const [serviceAlertContext, setServiceAlertContext] = useState<{ assetId: string; tab: 'activity' | 'external'; alertId?: string }>();
  const [serviceAssistantContext, setServiceAssistantContext] = useState<{ assetId: string; context: string }>();
  const [terminalNotice, terminalNoticeHolder] = notification.useNotification();
  const resetScopedState = useCallback(() => {
    updateRequestedPlatformPage();
    setRequestedPage('dashboard');
    setSettingsReturnPage('dashboard');
    setFindingAssetId(null);
    setTerminalAssetId(null);
    setSearchTarget(null);
    setCatalogTarget(undefined);
    setServiceProbeContext(undefined);
    setServiceAlertContext(undefined);
    setServiceAssistantContext(undefined);
  }, []);
  const { currentUser, authLoading, setCurrentUser } = useCurrentUser(resetScopedState);
  const [recoveryCodes, setRecoveryCodes] = useState<string[] | null>(null);
  const showRecoveryCodes = (codes: string[]) => {
    setCurrentUser(null);
    setRecoveryCodes(codes);
  };
  const scopeKey = JSON.stringify([currentUser?.id, currentUser?.role, currentUser?.access_revision ?? 0,
    currentUser?.asset_scope, currentUser?.enabled, permissionScope(currentUser)]);
  const allowed = (target: PageKey, action: 'read' | 'write' = 'read') => currentUser !== null && canAccessPage(currentUser, target, action);
  const permittedPage = (target: PageKey): PageKey => allowed(target) ? target
    : currentUser ? firstAccessiblePage(currentUser) : 'dashboard';
  const page = permittedPage(requestedPage);
  usePagePosition(page, !currentUser || !!(searchTarget || catalogTarget || serviceProbeContext
    || serviceAlertContext || serviceAssistantContext || findingAssetId));
  const standaloneTerminalAssetId = new URLSearchParams(window.location.search).get('terminal_asset');
  const navigate = (nextPage: PageKey) => {
    if (!allowed(nextPage)) return;
    if (['settings', 'security-settings'].includes(nextPage) && !['settings', 'security-settings'].includes(page)) setSettingsReturnPage(page);
    if (monitorPreview || new URLSearchParams(window.location.search).get('view') === 'dashboard-preview') {
      setMonitorPreview(false);
      const url = new URL(window.location.href);
      url.searchParams.delete('view');
      window.history.replaceState(window.history.state, '', url);
    }
    if (!['settings', 'security-settings'].includes(nextPage)) {
      setSearchTarget(null);
      setCatalogTarget(undefined);
      setServiceProbeContext(undefined);
      setServiceAlertContext(undefined);
      setServiceAssistantContext(undefined);
      if (nextPage !== 'findings' || searchTarget?.page === 'findings') setFindingAssetId(null);
      if (nextPage !== 'terminal') setTerminalAssetId(null);
    }
    setPage(nextPage);
  };
  const navigateToSearchResult = (target: NavigationTarget) => {
    if (!allowed(target.page)) return;
    navigate(target.page);
    setSearchTarget(target);
    setSearchNavigationId((value) => value + 1);
    if (target.page === 'findings') setFindingAssetId(target.assetId);
  };
  const openIncident = (incident: IncidentTarget) => navigateToSearchResult({ page: 'incidents', incident });
  const viewAssetFindings = (assetId: string) => {
    if (!allowed('findings')) return;
    setSearchTarget(null);
    setFindingAssetId(assetId);
    setPage('findings');
  };
  const openTerminalInPage = (assetId: string) => {
    if (!allowed('terminal', 'write')) return;
    setSearchTarget(null);
    terminalNotice.destroy('terminal-tab-request');
    setTerminalAssetId(assetId);
    setPage('terminal');
  };
  const openAssetTerminal = (assetId: string) => {
    if (!allowed('terminal', 'write')) return;
    try {
      openTerminalTab(assetId);
    } catch {
      openTerminalInPage(assetId);
      return;
    }
    terminalNotice.info({
      key: 'terminal-tab-request',
      message: '已请求打开 SSH',
      duration: 8,
      actions: <Button size="small" icon={<SquareTerminal size={15} />}
        onClick={() => openTerminalInPage(assetId)}>在当前页打开 SSH</Button>,
    });
  };
  const openServiceProbeHistory = (serviceId: string, probe: { id: string; name: string }) => {
    if (!allowed('probes')) return;
    const origin = catalogTarget;
    navigate('probes');
    if (origin?.id === serviceId) setCatalogTarget({ ...origin, page: 'probes' });
    setServiceProbeContext({ serviceId, probe });
  };
  const openCatalogTarget = (target: 'observability' | 'probes', service: { id: string; name: string }) => {
    if (!allowed('cmdb') || !allowed(target)) return;
    navigate(target);
    setCatalogTarget({ page: target, id: service.id, name: service.name });
  };
  const returnToCatalog = catalogTarget && allowed('cmdb')
    ? () => navigateToSearchResult({ page: 'cmdb', serviceId: catalogTarget.id })
    : undefined;
  const openServiceAlerts = (assetId: string, tab: 'activity' | 'external' = 'activity', alertId?: string) => {
    if (!allowed('alerts')) return;
    setServiceAlertContext({ assetId, tab, alertId }); setPage('alerts');
  };
  const openServiceAssistant = (assetId: string, context: string) => {
    if (!allowed('ops-assistant')) return;
    setServiceAssistantContext({ assetId, context }); setPage('ops-assistant');
  };
  useEffect(() => () => terminalNotice.destroy('terminal-tab-request'), [scopeKey, terminalNotice]);
  const signOut = async () => {
    try { await logout(); } finally { setCurrentUser(null); resetScopedState(); }
  };
  if (authLoading) return <main className="session-check" role="status" aria-label="正在确认登录状态">
    <Skeleton active paragraph={{ rows: 2 }} />
  </main>;
  if (!currentUser && recoveryCodes) return <MfaRecoveryDialog codes={recoveryCodes} onSaved={() => setRecoveryCodes(null)} />;
  if (!currentUser) return <AccessGate onAuthenticated={setCurrentUser} />;
  if (currentUser.must_change_password) {
    return <PasswordChangeGate onChanged={setCurrentUser} />;
  }
  if (new URLSearchParams(window.location.search).get('view') === 'docs') {
    return <UserDocsPage key={scopeKey} />;
  }
  if (monitorPreview && allowed('server-monitoring')) {
    return <AppShell key={scopeKey} currentUser={currentUser} onLogout={() => void signOut()} selectedPage="server-monitoring"
      onNavigate={navigate} onSearchNavigate={navigateToSearchResult}>
      {terminalNoticeHolder}
      <ServerMonitoringPreviewPage key={scopeKey} canManage={allowed('server-monitoring', 'write')} />
    </AppShell>;
  }
  if (new URLSearchParams(window.location.search).get('view') === 'dashboard-preview' && allowed('dashboard')) {
    return <AppShell key={scopeKey} currentUser={currentUser} onLogout={() => void signOut()} selectedPage="dashboard"
      onNavigate={navigate} onSearchNavigate={navigateToSearchResult}>
      {terminalNoticeHolder}
      <DashboardPreviewPage onNavigate={navigate} canNavigate={allowed} onOpenIncident={openIncident} />
    </AppShell>;
  }
  if (standaloneTerminalAssetId) {
    return allowed('terminal', 'write')
      ? <TerminalPage key={scopeKey} initialAssetId={standaloneTerminalAssetId} standalone
        canUseAssistant={allowed('ops-assistant')} />
      : <main className="auth-loading"><div role="alert">当前账号无权打开 SSH 会话</div></main>;
  }
  const settingsOpen = page === 'settings' || page === 'security-settings';
  const contentPage = settingsOpen ? permittedPage(settingsReturnPage) : page;
  return (
    <AppShell key={scopeKey} currentUser={currentUser} onLogout={() => void signOut()} selectedPage={page}
      hideNavigation={settingsOpen}
      onNavigate={navigate} onSearchNavigate={navigateToSearchResult}>
      {terminalNoticeHolder}
      <div className="workspace-settings-underlay" hidden={settingsOpen} key={scopeKey}>
      <ResourceVisibility.Provider value={!settingsOpen}>
      {contentPage === 'dashboard' ? <DashboardPage onNavigate={navigate} canNavigate={allowed} onOpenIncident={openIncident} onViewFindings={viewAssetFindings} onOpenTerminal={openAssetTerminal} />
        : contentPage === 'server-monitoring' ? <ServerMonitoringPreviewPage key={scopeKey} canManage={allowed('server-monitoring', 'write')} />
        : contentPage === 'cmdb' ? <CmdbPage currentUser={currentUser}
          key={searchTarget?.page === 'cmdb' ? `${searchTarget.serviceId}:${searchNavigationId}` : 'cmdb'}
          initialServiceId={searchTarget?.page === 'cmdb' ? searchTarget.serviceId : undefined} onOpenService={openCatalogTarget} />
        : contentPage === 'system' ? <SystemStatusPage />
        : contentPage === 'user-authorization' ? <SystemPage currentUser={currentUser} onLogout={() => void signOut()} onRecoveryCodes={showRecoveryCodes} usersOnly />
        : contentPage === 'user-security' ? <UserSecurityPage onLogout={() => void signOut()} onRecoveryCodes={showRecoveryCodes} />
        : contentPage === 'patches' ? <PatchesPage canFleet={currentUser.role === 'admin'} />
        : contentPage === 'automation' ? <AutomationPage onNavigate={navigate} currentUser={currentUser} />
        : contentPage === 'audit-log' ? <AuditLogPage />
        : isSecurityCheckPage(contentPage) ? <SecurityChecksPage activeKey={contentPage} onNavigate={navigate} currentUser={currentUser} />
        : contentPage === 'alerts' ? <EventsPage currentUser={currentUser} initialAssetId={serviceAlertContext?.assetId}
          initialTab={serviceAlertContext?.tab} initialAlertId={serviceAlertContext?.alertId}
          onOpenTerminal={openAssetTerminal} onOpenIncidents={() => navigate('incidents')} />
        : contentPage === 'incidents' ? <IncidentsPage currentUser={currentUser}
          initialIncident={searchTarget?.page === 'incidents' ? searchTarget.incident : undefined} />
        : contentPage === 'observability' ? <ObservabilityPage key={`observability:${catalogTarget?.id ?? ''}`}
          catalogService={catalogTarget?.page === 'observability' ? catalogTarget : undefined} onBackToService={returnToCatalog}
          onOpenProbeHistory={openServiceProbeHistory} onOpenAlerts={openServiceAlerts}
          onOpenFindings={viewAssetFindings} onOpenTerminal={openAssetTerminal} onOpenAssistant={openServiceAssistant} />
        : contentPage === 'probes' ? <ProbesPage key={`probes:${catalogTarget?.id ?? ''}`} currentUser={currentUser}
          initialServiceId={catalogTarget?.page === 'probes' ? catalogTarget.id : serviceProbeContext?.serviceId}
          initialProbe={serviceProbeContext?.probe} onBackToService={returnToCatalog} />
        : contentPage === 'terminal' ? <TerminalPage initialAssetId={terminalAssetId}
          canConnect={allowed('terminal', 'write')} canUseAssistant={allowed('ops-assistant')} />
        : contentPage === 'ops-assistant' ? <OperationsAssistantPage userId={currentUser.id} canReadAssets={allowed('assets')}
          initialAssetId={serviceAssistantContext?.assetId} initialContext={serviceAssistantContext?.context} />
        : contentPage === 'kubernetes-clusters' ? <KubernetesManagementPage currentUser={currentUser} />
            : contentPage === 'assets' ? <AssetsPage currentUser={currentUser}
              onViewFindings={allowed('findings') ? viewAssetFindings : undefined}
              onOpenTerminal={allowed('terminal', 'write') ? openAssetTerminal : undefined}
              key={searchTarget?.page === 'assets' ? `${searchTarget.assetId}:${searchNavigationId}` : 'assets'}
              initialAssetId={searchTarget?.page === 'assets' ? searchTarget.assetId : null}
              initialQuery={searchTarget?.page === 'assets' ? searchTarget.query : ''} /> : contentPage === 'scans' ? <ScanTasksPage currentUser={currentUser} />
        : contentPage === 'findings' ? <VulnerabilitiesPage initialAssetId={findingAssetId} canReadAssets={allowed('assets')}
          key={`${findingAssetId ?? 'all'}:${searchTarget?.page === 'findings' ? `${searchTarget.query}:${searchNavigationId}` : ''}`}
          initialQuery={searchTarget?.page === 'findings' ? searchTarget.query : ''}
          initialDisposition={searchTarget?.page === 'findings' ? 'all' : 'active'} />
          : contentPage === 'reports' ? <ReportsPage canReadTasks={allowed('scans')} canWrite={allowed('reports', 'write')} />
          : contentPage === 'credentials' ? <CredentialsPage />
            : contentPage === 'knowledge' ? <KnowledgePage /> : <AIAgentPage currentUser={currentUser} />}
      </ResourceVisibility.Provider>
      </div>
      {settingsOpen ? <PlatformSettingsPage currentUser={currentUser}
        initialCategory={page === 'security-settings' ? 'security' : 'basic'}
        onBack={() => setPage(permittedPage(settingsReturnPage))} /> : null}
    </AppShell>
  );
}
