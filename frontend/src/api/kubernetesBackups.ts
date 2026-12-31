import { request } from './kubernetes';
import { ApiError } from './client';

export interface BackupRegistration {
  expected_revision: number;
  name: string;
  storage_key: string;
  namespaces: string[];
  include_persistent_volumes: boolean;
  sha256: string;
  byte_size: number;
}

export interface KubernetesBackup extends Omit<BackupRegistration, 'expected_revision'> {
  id: string;
  cluster_revision: number;
  status: 'registered' | 'verified' | 'invalid';
  verification_error: string | null;
  verified_at: string | null;
  restore_target: { target_key: string; reason: string } | null;
}

function endpoint(cluster: string, backup?: string) {
  const base = `/api/v1/kubernetes/clusters/${encodeURIComponent(cluster)}/backups`;
  return backup ? `${base}/${encodeURIComponent(backup)}` : base;
}

export interface ColdReport {
  bundle_id: string;
  cluster_revision: number;
  node_count: number;
  control_plane_count: number;
  etcd_count: number;
  disk_count: number;
  volume_count: number;
  byte_size: number;
  archived_at: string;
  restored_at: string | null;
  inventory_sha256: string;
}

type ColdRecovery =
  | { status: 'unconfigured' | 'invalid'; reason: string; report: null; obsolete?: boolean }
  | { status: 'archived' | 'restored'; reason: string; report: ColdReport };

export async function getColdRecovery(cluster: string, revision: number, signal: AbortSignal): Promise<ColdRecovery> {
  const obsolete: ColdRecovery = { status: 'invalid', reason: '集群配置已变化，请刷新集群后重试', report: null, obsolete: true };
  let data: ColdRecovery;
  try {
    data = await request<ColdRecovery>(
      `${endpoint(cluster)}/cold-recovery?expected_revision=${revision}`, { signal }, '整集群冷备读取失败',
    );
  } catch (error) {
    // Replace the obsolete snapshot so another failed fetch cannot expose it again.
    if (error instanceof ApiError && error.status === 409) return obsolete;
    throw error;
  }
  const invalid: ColdRecovery = { status: 'invalid', reason: '冷备报告信息不完整，请核对离线清册', report: null };
  if (!data || typeof data.reason !== 'string') return invalid;
  if (data.status === 'unconfigured' || data.status === 'invalid') {
    return { status: data.status, reason: data.reason, report: null };
  }
  const r = data.report;
  if (!r || !['archived', 'restored'].includes(data.status)) return invalid;
  if (r.cluster_revision !== revision) return obsolete;
  if (typeof r.bundle_id !== 'string' || !r.bundle_id.trim() || !/^[a-f0-9]{64}$/.test(r.inventory_sha256)
    || ![r.node_count, r.control_plane_count, r.etcd_count, r.disk_count, r.volume_count, r.byte_size]
      .every(n => Number.isSafeInteger(n) && n >= 0)
    || !r.control_plane_count || !r.etcd_count || r.node_count < Math.max(r.control_plane_count, r.etcd_count)
    || r.disk_count < r.node_count || r.disk_count + r.volume_count > r.byte_size
    || !Number.isFinite(Date.parse(r.archived_at))
    || (data.status === 'restored' ? !r.restored_at || !Number.isFinite(Date.parse(r.restored_at))
      : r.restored_at !== null)) return invalid;
  return data;
}

export function listBackups(cluster: string, offset: number, signal: AbortSignal) {
  return request<{ items: KubernetesBackup[]; total: number }>(
    `${endpoint(cluster)}?offset=${offset}&limit=10`, { signal }, '备份记录读取失败',
  );
}

export function registerBackup(cluster: string, body: BackupRegistration, signal: AbortSignal) {
  return request<KubernetesBackup>(endpoint(cluster), {
    method: 'POST', body: JSON.stringify(body), signal,
  }, '备份登记失败');
}

export function verifyBackup(cluster: string, backup: string, signal: AbortSignal) {
  return request<KubernetesBackup>(`${endpoint(cluster, backup)}/verify`, { method: 'POST', signal },
    '备份文件校验失败', 60_000);
}

export function saveRestoreTarget(
  cluster: string, backup: string,
  body: { expected_revision: number; target_key: string; reason: string }, signal: AbortSignal,
) {
  return request<KubernetesBackup>(`${endpoint(cluster, backup)}/restore-target`, {
    method: 'PUT', body: JSON.stringify(body), signal,
  }, '恢复候选目标登记失败');
}
