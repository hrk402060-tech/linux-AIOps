import { ApiError, apiFetch } from './client';
import { apiErrorMessage } from '../utils/api-error-message';

export interface PatchAdvice {
  id: string; finding_id: string; asset_id: string; asset_name: string; cve_id: string;
  package_name: string; current_version: string; target_version: string; severity: string;
  source_name: string; vendor_url: string | null; evidence_chain: Array<Record<string, string>>;
  status: 'pending_approval' | 'pending_verification' | 'fixed' | 'ignored' | 'risk_accepted' | 'invalid_target' | 'manual_confirmation'; execution_enabled: boolean;
  target_version_relation?: 'lower_than_current' | 'equal_to_current' | 'higher_than_current' | 'unknown';
  target_version_issue?: string | null;
  execution_issue?: string | null;
  package_manager?: 'apt' | 'dnf' | 'yum' | null;
  package_arch?: string | null;
  verified_version?: string | null;
  change_status?: 'patch_applied' | 'patch_uncertain' | 'patch_rolled_back' | 'patch_rollback_uncertain';
  rollback_enabled?: boolean;
  rollback_id?: string;
  batch_finding_ids?: string[];
  batch_rollback_id?: string;
  batch_rollback_ids?: string[];
  batch_packages?: Array<{ name: string; before: string; after: string; observed?: string | null; arch?: string | null }>;
  rollback_plan: string;
  approval_phrase: string;
  history_count: number; latest_scan_id: string; latest_scan_name: string; latest_detected_at: string;
}

export async function getPatchAdvice(signal?: AbortSignal): Promise<PatchAdvice[]> {
  const rows = await getPatchAdviceForView(signal);
  return rows.map(item => ({ ...item, approval_phrase: '', rollback_id: undefined, batch_rollback_id: undefined,
    batch_rollback_ids: undefined, batch_finding_ids: undefined, evidence_chain: [] }));
}

export async function getPatchAdviceForView(signal?: AbortSignal): Promise<PatchAdvice[]> {
  const response = await apiFetch('/api/v1/patches', {
    cache: 'no-store',
    signal: signal ? AbortSignal.any([signal, AbortSignal.timeout(10_000)]) : AbortSignal.timeout(10_000),
  });
  if (!response.ok) throw new ApiError('补丁建议加载失败', response.status);
  return response.json() as Promise<PatchAdvice[]>;
}

export interface BatchTarget { finding_ids: string[]; rollback_id?: string }
export interface BatchPlan {
  plan_id: string; expires_at: string;
  packages: Array<{ name: string; manager: 'apt' | 'dnf' | 'yum'; arch: string; before: string; after: string }>;
}
export interface BatchConfirmation { plan_id: string; reason: string; confirmation: string }

export async function preflightBatch(target: BatchTarget, signal: AbortSignal): Promise<BatchPlan> {
  const result = await batchRequest('preflight', target, signal);
  return result.json() as Promise<BatchPlan>;
}

export async function executeBatch(target: BatchTarget, approval: BatchConfirmation): Promise<void> {
  await batchRequest('execute', { ...target, ...approval });
}

async function batchRequest(
  phase: 'preflight' | 'execute', payload: BatchTarget | (BatchTarget & BatchConfirmation), signal?: AbortSignal,
): Promise<Response> {
  const fallback = phase === 'preflight' ? '联合预检失败，请核对后重新预检'
    : '整批结果未核实，请检查软件包事务并复扫，禁止直接重试';
  const timeout = AbortSignal.timeout(110_000);
  const response = await apiFetch(`/api/v1/patches/batches/${phase}`, {
    method: 'POST', cache: 'no-store', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload), signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
  }).catch((error: unknown) => { throw new Error(fallback, { cause: error }); });
  if (!response.ok) {
    const body = await response.json().catch(() => null) as { detail?: unknown } | null;
    throw new ApiError(apiErrorMessage(body?.detail, fallback), response.status);
  }
  return response;
}

export async function approvePatchAdvice(id: string, reason: string, confirmation: string): Promise<PatchAdvice> {
  return submitPatchAction(id, 'approve', reason, confirmation, 10_000, '补丁建议审批失败');
}

export async function executePatchAdvice(id: string, reason: string, confirmation: string): Promise<PatchAdvice> {
  return submitPatchAction(id, 'execute', reason, confirmation, 110_000, '更新结果未确认，请核对服务器版本后再操作');
}

export async function rollbackPatchAdvice(id: string, reason: string, confirmation: string, receipt: string): Promise<PatchAdvice> {
  return submitPatchAction(id, 'rollback', reason, confirmation, 110_000, '回退结果未确认，请核对服务器版本后再操作', receipt);
}

async function submitPatchAction(
  id: string, action: 'approve' | 'execute' | 'rollback', reason: string, confirmation: string,
  timeout: number, fallback: string, rollback_id?: string,
): Promise<PatchAdvice> {
  const response = await apiFetch(`/api/v1/patches/${encodeURIComponent(id)}/${action}`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ reason, confirmation, rollback_id }), signal: AbortSignal.timeout(timeout),
  }).catch((error: unknown) => {
    if (action !== 'approve') throw new Error(fallback, { cause: error });
    throw error;
  });
  if (!response.ok) {
    const body = (await response.json().catch(() => null)) as { detail?: unknown } | null;
    throw new Error(apiErrorMessage(body?.detail, fallback));
  }
  return response.json() as Promise<PatchAdvice>;
}
