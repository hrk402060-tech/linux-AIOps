import { useEffect, useState } from 'react';
import { Alert, Button, Spin, Tabs } from 'antd';
import type { AuthUser } from '../api/auth';
import { getKubernetesClusters, kubernetesRequestError, type KubernetesCluster } from '../api/kubernetes';
import { KubernetesClustersPage } from './KubernetesClustersPage';
import { KubernetesChangesPage } from './KubernetesChangesPage';
import { KubernetesOverviewPage } from './KubernetesOverviewPage';

export function KubernetesManagementPage({ currentUser }: { currentUser: Pick<AuthUser, 'role'> }) {
  const [manualTab, setManualTab] = useState<string>();
  const [defaultTab, setDefaultTab] = useState<'connections' | 'overview'>();
  const [selected, setSelected] = useState<KubernetesCluster>();
  const [loadError, setLoadError] = useState('');
  const [attempt, setAttempt] = useState(0);
  const admin = currentUser.role === 'admin';
  useEffect(() => {
    if (!admin || manualTab || defaultTab) return;
    let live = true;
    setLoadError('');
    getKubernetesClusters({ status: 'active', limit: 1 }).then(({ items }) => {
      if (!live) return;
      const active = items.find((item) => item.lifecycle === 'active');
      setSelected(active);
      setDefaultTab(active ? 'overview' : 'connections');
    }).catch((error: unknown) => { if (live) setLoadError(kubernetesRequestError(error)); });
    return () => { live = false; };
  }, [admin, manualTab, defaultTab, attempt]);
  const tab = admin ? manualTab ?? defaultTab : 'connections';
  return <div className="kubernetes-management">
    <Tabs activeKey={tab ?? ''} onChange={setManualTab} items={[
      { key: 'connections', label: '集群接入' }, { key: 'overview', label: '集群总览' },
      ...(admin ? [{ key: 'changes', label: '变更预检' }] : []),
    ]} />
    {!tab ? (loadError ? <Alert type="error" showIcon message={loadError}
      action={<Button onClick={() => setAttempt((value) => value + 1)}>重试</Button>} />
      : <div className="k8s-loading" role="status"><Spin /><span>正在加载集群</span></div>)
      : tab === 'connections' ? <KubernetesClustersPage currentUser={currentUser} onOpenOverview={(cluster) => {
        setSelected(cluster); setManualTab('overview');
      }} /> : tab === 'changes' && admin ? <KubernetesChangesPage initialCluster={selected} />
      : <KubernetesOverviewPage currentUser={currentUser} initialCluster={selected}
        onOpenConnections={() => setManualTab('connections')} />}
  </div>;
}
