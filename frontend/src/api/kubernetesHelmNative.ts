import { request } from './kubernetes';

export type HelmMode = 'install' | 'upgrade' | 'rollback' | 'uninstall';
export type HelmTarget = {
  id: string; namespace: string; release: string; chart: string; writable: boolean;
  versions: { version: string; digest: string; source: 'local' | 'repository' }[];
};
export type HelmRevision = { revision: number; status: string; version: string };
export type HelmPlan = {
  target: string; namespace: string; release: string; chart: string; mode: HelmMode;
  version: string; revision: number | null; current_revision: number; current_version?: string;
  chart_digest: string; manifest_digest: string; values_digest: string;
  resources: { kind: string; name: string; api_version: string }[];
};
export type HelmOrder = {
  id: string; requested_by: string; reviewed_by: string | null; result: string | null;
  reason: string; review_reason: string | null; created_at: string; expires_at: string;
  status: string; plan: HelmPlan; can_execute: boolean; can_review: boolean; can_reconcile: boolean;
};
export type HelmInput = {
  target: string; expected_revision: number; mode: HelmMode; values?: string; version?: string; revision?: number;
};
export type HelmPreview = HelmPlan & { digest: string };

function path(id: string): string {
  return `/api/v1/kubernetes/clusters/${encodeURIComponent(id)}/helm-native`;
}

export function getHelmTargets(id: string, signal: AbortSignal): Promise<{ items: HelmTarget[] }> {
  return request(path(id), { signal });
}

export function getHelmState(id: string, target: string, signal: AbortSignal): Promise<{ history: HelmRevision[] }> {
  return request(`${path(id)}/${encodeURIComponent(target)}`, { signal }, 'Helm 发布读取失败', 50_000);
}

export function getHelmOrders(id: string, offset: number, limit: number, signal: AbortSignal):
Promise<{ items: HelmOrder[]; total: number }> {
  return request(`${path(id)}/requests?offset=${offset}&limit=${limit}`, { signal });
}

export function changeHelm<T>(id: string, suffix: string, payload: object, signal: AbortSignal): Promise<T> {
  return request(path(id) + suffix, { method: 'POST', body: JSON.stringify(payload), signal }, 'Helm 请求失败', 55_000);
}
