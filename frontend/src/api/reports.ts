import { ApiError, apiFetch } from './client';
import { denyResource, invalidateResources, resourceGeneration } from '../hooks/resourceStore';
import type { ReportCreate, ScanReport } from '../types/report';

const endpoint = '/api/v1/reports';

async function request<T>(url: string, options?: RequestInit): Promise<T> {
  const response = await apiFetch(url, {
    ...options,
    headers: {
      'Content-Type': 'application/json',
      ...options?.headers,
    },
  });
  if (!response.ok) {
    const body = (await response.json().catch(() => null)) as { detail?: string } | null;
    throw new ApiError(body?.detail ?? '请求失败，请稍后重试', response.status);
  }
  return (await response.json()) as T;
}

export interface ReportPage {
  total: number;
  items: ScanReport[];
  assets: ScanReport['asset_snapshot'];
  summary: { total: number; pdf: number; docx: number; failed: number };
}

export function getReports(filters: Record<string, string>, page: number, signal: AbortSignal) {
  const query = new URLSearchParams({ offset: String((page - 1) * 10), limit: '10', ...filters });
  return request<ReportPage>(`${endpoint}?${query}`, { signal });
}

export function getReport(id: string, signal: AbortSignal): Promise<ScanReport> {
  return request<ScanReport>(`${endpoint}/${encodeURIComponent(id)}`, {
    signal: AbortSignal.any([signal, AbortSignal.timeout(10_000)]),
  });
}

export function createReport(payload: ReportCreate): Promise<ScanReport> {
  return request<ScanReport>(endpoint, { method: 'POST', body: JSON.stringify(payload) });
}

export function retryReport(id: string): Promise<ScanReport> {
  return request<ScanReport>(endpoint + '/' + id + '/retry', {
    method: 'POST', body: JSON.stringify({}),
  });
}

export async function downloadReport(item: ScanReport): Promise<void> {
  const generation = resourceGeneration();
  const response = await apiFetch(endpoint + '/' + encodeURIComponent(item.id) + '/download', { cache: 'no-store' });
  if (generation !== resourceGeneration()) return;
  if (!response.ok) {
    const error = new ApiError('报告下载失败', response.status);
    if ([403, 404, 410].includes(response.status)) {
      denyResource('reports', error);
      invalidateResources(['reports', 'audit-log']);
    }
    throw error;
  }
  // This GET commits the download counter and audit entry before streaming the file.
  invalidateResources(['reports', 'audit-log']);
  const file = await response.blob();
  if (generation !== resourceGeneration()) return;
  const blobUrl = URL.createObjectURL(file);
  try {
    const anchor = document.createElement('a');
    anchor.href = blobUrl;
    anchor.download = item.file_name ?? 'scan-report.' + item.format;
    anchor.click();
  } finally {
    URL.revokeObjectURL(blobUrl);
  }
}
