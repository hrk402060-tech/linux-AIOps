import { useEffect, useState } from 'react';
import { Alert, Pagination, Select, Space } from 'antd';
import { getKubernetesClusters, type KubernetesCluster } from '../api/kubernetes';
import type { ChangeParameters } from '../api/kubernetesChanges';
import { ResourceFailure } from '../components/ResourceFailure';
import { usePageState } from '../hooks/useResource';
import { usePagedResource } from '../hooks/usePagedResource';

export type ChangeAction = ChangeParameters['action'];
export type Target = Pick<KubernetesCluster, 'id' | 'revision'>;
export type ChangeLink = (cluster: KubernetesCluster, action?: ChangeAction) => void;
const pageSize = 50;

export function useChangeTarget(initial?: Target) {
  const [saved, setSaved] = usePageState<Target | undefined>('kubernetes:change-target', undefined);
  const [selection, setSelection] = useState<Target | undefined>(() =>
    initial ? { id: initial.id, revision: initial.revision } : saved);
  useEffect(() => setSaved(selection), [selection, setSaved]);
  const list = usePagedResource(['kubernetes', 'operation-targets', 'active'],
    (page, signal) => getKubernetesClusters({ status: 'active', offset: (page - 1) * pageSize, limit: pageSize }, signal),
    { volatile: false, staleMs: 0, maxAgeMs: 60_000, pageStateKey: 'kubernetes:target-page' });
  const options = list.data?.items.filter(item => item.lifecycle === 'active') ?? [];
  const match = options.find(item => item.id === selection?.id);
  const cluster = match && match.revision === selection?.revision ? match : undefined;
  const unavailable = list.loading || list.refreshing || !!list.error || list.requestedPage !== list.page;
  const warning = selection && !cluster && !unavailable && list.data
    ? match ? '集群修订已变化，请重新选择目标集群' : '目标集群不在当前可用列表，请重新选择'
    : undefined;
  const select = (id?: string) => {
    const chosen = options.find(item => item.id === id);
    setSelection(chosen && { id: chosen.id, revision: chosen.revision });
  };
  return { cluster, list, options, unavailable, warning, select };
}

export function ChangeTargetPicker({ target, busy, onChange, children }: {
  target: ReturnType<typeof useChangeTarget>; busy?: boolean; onChange?: () => void; children?: React.ReactNode;
}) {
  const { list, cluster, options, warning, select } = target;
  return <>
    <ResourceFailure title="目标集群" {...list} retained={!!list.data} />
    <Space wrap className="k8s-preflight-controls">
      <Select aria-label="目标集群" className="k8s-operation-select" showSearch optionFilterProp="label"
        placeholder="选择目标集群" loading={list.loading} value={cluster?.id} disabled={busy || list.loading}
        onChange={id => { select(id); onChange?.(); }} notFoundContent="无启用的集群"
        options={options.map(item => ({ value: item.id, label: item.name }))} />
      {list.data && list.data.total > pageSize && <Pagination simple current={list.page}
        pageSize={pageSize} total={list.data.total} disabled={busy}
        onChange={page => { select(); onChange?.(); list.setPage(page); }} />}
      {children}
    </Space>
    {warning && <Alert type="warning" showIcon message={warning} />}
    {list.data?.total === 0 && !warning && <Alert type="info" showIcon message="暂无启用的集群，请先在集群接入中登记。" />}
  </>;
}
