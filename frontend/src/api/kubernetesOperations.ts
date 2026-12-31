import { request } from './kubernetes';
import type { ChangeParameters } from './kubernetesChanges';

interface OperationSummary {
  id: string;
  action: ChangeParameters['action'] | 'helm_adopt';
  label: string;
  summary: string;
  reason: string;
}

export interface OperationProfile extends OperationSummary {
  available: boolean;
}

export interface ClusterOperation extends OperationSummary {
  profile_id: string;
  cluster_revision: number;
  status: 'pending' | 'approved' | 'rejected' | 'running' | 'succeeded' | 'failed' | 'unknown' | 'expired';
  requested_by: string;
  reviewed_by: string | null;
  review_reason: string | null;
  created_at: string;
  expires_at: string;
  updated_at: string;
  result: string | null;
  trace_id: string;
  can_review: boolean;
  can_execute: boolean;
  can_reconcile: boolean;
}

export type OperationWrite =
  | { kind: 'submit'; body: { expected_revision: number; profile_id: string; reason: string; request_id: string } }
  | { kind: 'review'; id: string; body: { decision: 'approve' | 'reject'; reason: string } }
  | { kind: 'execute' | 'reconcile'; id: string };

const path = (id: string): string => `/api/v1/kubernetes/clusters/${encodeURIComponent(id)}/operations`;

export function getOperationProfiles(id: string, signal: AbortSignal): Promise<{ items: OperationProfile[] }> {
  return request(`${path(id)}/profiles`, { signal }, '变更方案读取失败');
}

export function getClusterOperations(id: string, offset: number, limit: number, signal: AbortSignal):
Promise<{ items: ClusterOperation[]; total: number }> {
  return request(`${path(id)}?offset=${offset}&limit=${limit}`, { signal }, '变更工单读取失败');
}

export function updateClusterOperation(id: string, change: OperationWrite, signal: AbortSignal): Promise<ClusterOperation> {
  const suffix = change.kind === 'submit' ? '' : `/${encodeURIComponent(change.id)}/${change.kind}`;
  return request(path(id) + suffix, {
    method: 'POST', body: JSON.stringify('body' in change ? change.body : {}), signal,
  }, '工单请求失败，请核对最新记录', change.kind === 'execute' ? 60_000 : 15_000);
}
