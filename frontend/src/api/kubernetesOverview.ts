import { request } from './kubernetes';

export type KubernetesCollectionState = 'unobserved' | 'queued' | 'running' | 'complete' | 'partial' | 'failed' | 'cancelled';
export interface KubernetesResourceSummary {
  state: 'complete' | 'partial' | 'failed' | 'unobserved';
  observed_count: number;
  total: number | null;
  error_code: string | null;
}
export interface KubernetesMetrics {
  state: 'unavailable' | 'complete' | 'partial';
  cpu_cores: number | null;
  cpu_allocatable_cores: number | null;
  cpu_capacity_cores?: number | null;
  cpu_percent: number | null;
  memory_bytes: number | null;
  memory_allocatable_bytes: number | null;
  memory_capacity_bytes?: number | null;
  memory_percent: number | null;
  covered_nodes: number;
  total_nodes: number | null;
  sample_time: string | null;
  window: string | null;
  source: 'metrics.k8s.io' | 'prometheus';
  native_error_code?: string;
  expired?: boolean;
  expires_at?: string;
  error_code: string | null;
}
export interface KubernetesOverview {
  cluster_id: string;
  collection_state: KubernetesCollectionState;
  collection_finished_at?: string | null;
  freshness: 'unobserved' | 'fresh' | 'stale' | 'unavailable';
  run_id: string | null;
  snapshot_run_id: string | null;
  observed_at: string | null;
  last_success_at: string | null;
  counts: Record<'nodes' | 'nodes_ready' | 'nodes_not_ready' | 'namespaces' | 'pods' |
    'pods_abnormal' | 'deployments' | 'statefulsets' | 'daemonsets' | 'services' | 'warning_events', number | null>;
  resources: Record<string, KubernetesResourceSummary>;
  metrics: KubernetesMetrics;
  warnings: Array<{ reason: string; target: string; namespace: string | null; count: number | null; last_seen: string | null }>;
  errors: Array<{ resource: string; code: string; message: string }>;
}
export interface KubernetesRefresh {
  cluster_id: string;
  run_id: string;
  state: 'queued' | 'running';
  merged: boolean;
}
export type KubernetesResourceKind =
  | 'nodes' | 'namespaces' | 'pods' | 'deployments' | 'statefulsets'
  | 'daemonsets' | 'services' | 'events';
export interface KubernetesResourceItem {
  kind: string;
  uid: string;
  name: string;
  namespace: string | null;
  created_at?: string;
  resource_version?: string;
  [key: string]: unknown;
}
export interface KubernetesResourceList {
  cluster_id: string;
  kind: KubernetesResourceKind;
  run_id: string | null;
  state: KubernetesCollectionState | 'unobserved';
  observed_at: string | null;
  resource_state: KubernetesResourceSummary['state'];
  resource_total: number | null;
  browse_complete: boolean;
  available_count: number;
  partial: boolean;
  total: number | null;
  items: KubernetesResourceItem[];
}
export interface KubernetesResourceDetail {
  cluster_id: string;
  kind: KubernetesResourceKind;
  run_id: string;
  state: KubernetesCollectionState;
  observed_at: string | null;
  item: KubernetesResourceItem;
}
const root = '/api/v1/kubernetes/clusters';

export function getKubernetesOverview(id: string, signal?: AbortSignal): Promise<KubernetesOverview> {
  return request<KubernetesOverview>(`${root}/${encodeURIComponent(id)}/overview`, { signal });
}
export function refreshKubernetesOverview(id: string, signal?: AbortSignal): Promise<KubernetesRefresh> {
  return request<KubernetesRefresh>(`${root}/${encodeURIComponent(id)}/refresh`, { method: 'POST', signal });
}
export function getKubernetesResources(
  id: string, kind: KubernetesResourceKind,
  params: { namespace?: string; search?: string; status?: string; offset?: number; limit?: number; snapshot_run_id?: string } = {},
  signal?: AbortSignal,
): Promise<KubernetesResourceList> {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== '') query.set(key, String(value));
  }
  const suffix = query.toString() ? `?${query.toString()}` : '';
  return request<KubernetesResourceList>(
    `${root}/${encodeURIComponent(id)}/resources/${encodeURIComponent(kind)}${suffix}`, { signal },
  );
}
export function getKubernetesResource(
  id: string, kind: KubernetesResourceKind, uid: string, snapshotRunId: string, signal?: AbortSignal,
): Promise<KubernetesResourceDetail> {
  const query = new URLSearchParams({ snapshot_run_id: snapshotRunId });
  return request<KubernetesResourceDetail>(
    `${root}/${encodeURIComponent(id)}/resources/${encodeURIComponent(kind)}/${encodeURIComponent(uid)}?${query}`,
    { signal },
  );
}
