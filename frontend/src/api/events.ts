import { ApiError, apiFetch } from './client';

export interface SecurityEvent {
  id: string; title: string; asset_id: string | null; asset_name: string;
  severity: string; source: string; status: string; recovered: boolean; occurred_at: string;
}
export interface EventAudit { status: string; reason: string; operator: string; created_at: string }
export interface MonitoringPolicy {
  asset_id: string; cpu_threshold: number; memory_threshold: number; swap_threshold: number;
  disk_threshold: number; inode_threshold: number; load_threshold: number; duration_minutes: number;
  recovery_notify: boolean; maintenance_start: string | null; maintenance_end: string | null;
}
export interface MonitoringOverview { assets: Array<{ asset_id: string; asset_name: string; policy: MonitoringPolicy }> }
export async function eventRequest<T>(url: string, payload?: object, method = 'POST', signal?: AbortSignal): Promise<T> {
  const response = await apiFetch(url, {
    signal: signal ? AbortSignal.any([signal, AbortSignal.timeout(15_000)]) : AbortSignal.timeout(15_000),
    method: payload ? method : 'GET',
    headers: { 'Content-Type': 'application/json' },
    body: payload ? JSON.stringify(payload) : undefined,
  });
  if (!response.ok) throw new ApiError('事件请求失败，请检查权限或重试', response.status);
  return response.json() as Promise<T>;
}

export const getMonitoringOverview = (signal?: AbortSignal) =>
  eventRequest<MonitoringOverview>('/api/v1/monitoring/overview', undefined, 'GET', signal);

export const updateMonitoringPolicy = (assetId: string, policy: Partial<MonitoringPolicy>) =>
  eventRequest<MonitoringPolicy>(`/api/v1/monitoring/assets/${assetId}/policy`, policy, 'PATCH');
