import { apiFetch, parseApiResponse } from './client';
import type { DashboardSnapshot } from '../types/dashboard';

export interface DashboardSections {
  operations: Pick<DashboardSnapshot, 'operations' | 'attention_items' | 'active_alerts'>;
  services: Pick<DashboardSnapshot, 'assets' | 'service_health' | 'catalog' | 'vulnerabilities' | 'resource_trends'>;
  history: Pick<DashboardSnapshot, 'knowledge' | 'recent_scans'>;
}

export async function getDashboardSection<K extends keyof DashboardSections>(
  section: K, signal: AbortSignal,
): Promise<DashboardSections[K]> {
  const response = await apiFetch(`/api/v1/dashboard?section=${section}`, {
    signal: AbortSignal.any([signal, AbortSignal.timeout(10_000)]),
  });
  signal.throwIfAborted();
  return parseApiResponse<DashboardSections[K]>(response, '总览数据加载失败');
}
