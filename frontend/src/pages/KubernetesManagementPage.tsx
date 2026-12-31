import { useEffect, useState } from 'react';
import { Alert, Button, Skeleton, Tabs } from 'antd';
import { usePageState, useResource } from '../hooks/useResource';
import type { AuthUser } from '../api/auth';
import { getKubernetesClusters, kubernetesRequestError, type KubernetesCluster } from '../api/kubernetes';
import { KubernetesClustersPage } from './KubernetesClustersPage';
import { KubernetesChangesPage } from './KubernetesChangesPage';
import type { ChangeAction, ChangeLink, Target } from './KubernetesChangesPageTarget';
import { KubernetesOperationsPage } from './KubernetesOperationsPage';
import { KubernetesOverviewPage } from './KubernetesOverviewPage';

async function readLanding(signal: AbortSignal): Promise<{ id: string } | null> {
  const { items } = await getKubernetesClusters({ status: 'active', limit: 1 }, signal);
  const active = items.find(item => item.lifecycle === 'active');
  return active ? { id: active.id } : null;
}

export function KubernetesManagementPage({ currentUser }: { currentUser: Pick<AuthUser, 'role'> }) {
  const admin = currentUser.role === 'admin';
  const [manualTab, setManualTab] = usePageState<string | undefined>(admin ? 'kubernetes:tab' : null, undefined);
  const [selected, setSelected] = useState<KubernetesCluster>();
  const [handoff, setHandoff] = useState<{ target: Target; action?: ChangeAction }>();
  const openChange = (tab: 'changes' | 'operations'): ChangeLink => (cluster, action) => {
    setHandoff({ target: { id: cluster.id, revision: cluster.revision }, action });
    setManualTab(tab);
  };
  const landing = useResource(['kubernetes', 'landing'], readLanding, {
    enabled: admin && !manualTab, staleMs: 15_000, maxAgeMs: 60_000, cancelOnUnmount: true,
  });
  const [entered, setEntered] = useState<'connections' | 'overview'>();
  const defaultTab = landing.data === undefined ? undefined : landing.data ? 'overview' : 'connections';
  // A background change to the default must not interrupt an already open view.
  useEffect(() => { if (!entered && defaultTab) setEntered(defaultTab); }, [entered, defaultTab]);
  const tab = admin ? manualTab ?? entered ?? defaultTab : 'connections';
  return <div className="kubernetes-management">
    <div className="page-heading"><div><h1>Kubernetes 管理</h1><p className="page-subtitle">接入集群、查看只读资源快照，并对变更进行预检与审批。</p></div></div>
    <Tabs activeKey={tab ?? ''} onChange={key => { setHandoff(undefined); setSelected(undefined); setManualTab(key); }} items={[
      { key: 'connections', label: '集群接入' }, { key: 'overview', label: '集群总览' },
      ...(admin ? [{ key: 'changes', label: '变更预检' }, { key: 'operations', label: '变更工单' }] : []),
    ]} />
    {!tab ? (landing.error ? <Alert type="error" showIcon message={kubernetesRequestError(landing.error)}
      action={<Button onClick={() => void landing.refresh()}>重试</Button>} />
      : <Skeleton active paragraph={{ rows: 4 }} />)
      : tab === 'connections' ? <KubernetesClustersPage currentUser={currentUser} onOpenOverview={(cluster) => {
        setSelected(cluster); setManualTab('overview');
      }} /> : tab === 'changes' && admin ? <KubernetesChangesPage initialCluster={handoff?.target}
        initialAction={handoff?.action} onOperations={openChange('operations')} />
      : tab === 'operations' && admin ? <KubernetesOperationsPage initialCluster={handoff?.target}
        initialAction={handoff?.action} onPreflight={openChange('changes')} />
      : <KubernetesOverviewPage currentUser={currentUser} initialCluster={selected ?? landing.data ?? undefined}
        onOpenConnections={() => { setSelected(undefined); setManualTab('connections'); }} />}
  </div>;
}
