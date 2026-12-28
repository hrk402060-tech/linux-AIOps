import { apiFetch, parseApiResponse } from './client';
import type { DashboardAttentionItem, DashboardSnapshot } from '../types/dashboard';

export interface DashboardSections {
  operations: Pick<DashboardSnapshot, 'operations' | 'attention_items' | 'attention_total' | 'active_alerts'>;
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

export interface DashboardAttentionPage {
  items: DashboardAttentionItem[];
  total: number;
}

export type DashboardAttentionKind = 'alert' | 'monitoring' | 'incident' | 'task' | 'probe';

export async function getDashboardAttention(
  offset: number, limit: number, kind: DashboardAttentionKind | 'all', signal: AbortSignal,
): Promise<DashboardAttentionPage> {
  const kindQuery = kind === 'all' ? '' : `&kind=${kind}`;
  const response = await apiFetch(`/api/v1/dashboard/attention?offset=${offset}&limit=${limit}${kindQuery}`, {
    signal: AbortSignal.any([signal, AbortSignal.timeout(10_000)]),
  });
  signal.throwIfAborted();
  return parseApiResponse<DashboardAttentionPage>(response, '全部待办加载失败');
}
