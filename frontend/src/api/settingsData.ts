import { apiFetch, parseApiResponse } from './client';

export type CleanupScope = 'monitoring_snapshots' | 'cleanup_runs' | 'verification_runs';
type ManualCleanup = { scope: Exclude<CleanupScope, 'monitoring_snapshots'>; retention_days: number };
export interface CleanupPreview {
  scope?: CleanupScope;
  retention_days: number; cutoff_at: string;
  expires_at: string; confirmation_token: string;
  counts: Array<{ resource: string; label: string; count: number }>; total: number;
}
export interface SettingsDataJob {
  id: string; kind: 'cleanup' | 'backup' | 'verify_backup';
  status: 'queued' | 'running' | 'completed' | 'failed';
  created_at: string; started_at: string | null; finished_at: string | null; error_code: string | null;
  result: {
    scope?: CleanupScope; retention_days?: number;
    verified?: boolean; verification_target?: string; filename?: string; table_count?: number;
    row_count?: number; bytes?: number; sha256?: string; key_version?: string;
    requires_original_master_key?: boolean; total?: number;
    counts?: Array<{ resource: string; label: string; count: number }>;
  };
}
const base = '/api/v1/system/data-jobs';
export async function getCleanupPreview(signal?: AbortSignal, manual?: ManualCleanup): Promise<CleanupPreview> {
  const timeout = AbortSignal.timeout(10_000);
  const query = manual ? `?scope=${manual.scope}&retention_days=${manual.retention_days}` : '';
  return parseApiResponse<CleanupPreview>(await apiFetch(`${base}/preview${query}`, {
    cache: 'no-store', signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
  }), '清理范围统计失败');
}
export interface SettingsJobPage { items: SettingsDataJob[]; total: number }
export async function getSettingsDataJobs(
  signal?: AbortSignal, category?: 'cleanup' | 'backup', offset = 0, limit = 8,
): Promise<SettingsJobPage> {
  const init = signal ? { signal: AbortSignal.any([signal, AbortSignal.timeout(10_000)]) } : undefined;
  const query = category ? `?category=${category}&offset=${offset}&limit=${limit}` : '';
  const result = await parseApiResponse<SettingsJobPage>(await apiFetch(base + query, init), '数据任务加载失败');
  if (!category) return { items: result.items, total: result.total ?? result.items.length };
  if (!Number.isSafeInteger(result.total) || result.total < 0 ||
      result.items.some(item => (item.kind === 'cleanup') !== (category === 'cleanup'))) {
    throw new Error('任务列表暂不可用，请刷新后重试');
  }
  return result;
}
export async function createSettingsDataJob(payload: {
  kind: SettingsDataJob['kind']; confirmation: string; backup_job_id?: string; preview?: CleanupPreview;
}): Promise<SettingsDataJob> {
  return parseApiResponse<SettingsDataJob>(await apiFetch(base, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
  }), '数据任务提交失败');
}
