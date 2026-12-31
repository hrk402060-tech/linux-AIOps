import { ApiError, apiFetch, parseApiResponse } from './client';
import { invalidateWrite } from './queryPolicy';
import { resourceGeneration } from '../hooks/resourceStore';
import type {
  KnowledgeAdvisory, KnowledgeBackfill, KnowledgeBackfillPayload, KnowledgeCoverage,
  KnowledgeImportPayload, KnowledgeRelease, KnowledgeSource, KnowledgeSummary, KnowledgeSyncRun,
} from '../types/knowledge';

const endpoint = '/api/v1/knowledge';

async function request<T>(url: string, options?: RequestInit): Promise<T> {
  const response = await apiFetch(url, {
    ...options,
    headers: {
      'Content-Type': 'application/json',
      ...options?.headers,
    },
  });
  return parseApiResponse<T>(response, '请求失败，请稍后重试');
}

export const getKnowledgeSummary = () => request<KnowledgeSummary>(`${endpoint}/summary`);
export const getKnowledgeCoverage = () => request<KnowledgeCoverage>(`${endpoint}/coverage`);
export const getKnowledgeAdvisories = () => request<KnowledgeAdvisory[]>(`${endpoint}/advisories`);
export const getKnowledgeSources = () => request<KnowledgeSource[]>(`${endpoint}/sources`);
export const getKnowledgeReleases = () => request<KnowledgeRelease[]>(`${endpoint}/releases`);
export const getKnowledgeSyncRuns = (signal?: AbortSignal) => request<KnowledgeSyncRun[]>(`${endpoint}/sync-runs`,
  signal ? { signal: AbortSignal.any([signal, AbortSignal.timeout(10_000)]) } : undefined);

export function importKnowledgePackage(payload: KnowledgeImportPayload): Promise<KnowledgeRelease> {
  return request<KnowledgeRelease>(`${endpoint}/imports`, { method: 'POST', body: JSON.stringify(payload) });
}

export function rollbackKnowledgeRelease(id: string): Promise<KnowledgeRelease> {
  return request<KnowledgeRelease>(`${endpoint}/releases/${id}/rollback`, { method: 'POST' });
}

export async function syncKnowledgeSource(id: string): Promise<KnowledgeSyncRun> {
  const url = `${endpoint}/sources/${encodeURIComponent(id)}/sync`;
  const scope = resourceGeneration();
  try {
    return await request<KnowledgeSyncRun>(url, { method: 'POST', signal: AbortSignal.timeout(110_000) });
  } catch (error) {
    // A failed sync can commit a failure record even when the write returns 422.
    if (scope === resourceGeneration() && (!(error instanceof ApiError) || error.status >= 500
      || [408, 409, 422].includes(error.status))) invalidateWrite(url);
    throw error;
  }
}

export const getKnowledgeBackfills = () => request<KnowledgeBackfill[]>(`${endpoint}/backfills`);

export function createKnowledgeBackfill(payload: KnowledgeBackfillPayload): Promise<KnowledgeBackfill> {
  return request<KnowledgeBackfill>(`${endpoint}/backfills`, { method: 'POST', body: JSON.stringify(payload) });
}

export function resumeKnowledgeBackfill(id: string): Promise<KnowledgeBackfill> {
  return request<KnowledgeBackfill>(`${endpoint}/backfills/${id}/resume`, { method: 'POST' });
}

export function cancelKnowledgeBackfill(id: string): Promise<KnowledgeBackfill> {
  return request<KnowledgeBackfill>(`${endpoint}/backfills/${id}/cancel`, { method: 'POST' });
}
