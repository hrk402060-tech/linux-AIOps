import { ApiError, apiFetch } from './client';
import { apiErrorMessage } from '../utils/api-error-message';

export type FleetSummary = {
  id: string; size: number; owner: string; total_hosts: number; updated_at: string; state: string;
  version: number; issue: string; current: number | null; expires_at: string | null;
  wave: number[]; rollback: boolean; mine: boolean; can_rollback: boolean; stalled: boolean;
};
export type FleetHost = {
  name: string; asset_id: string; state: string; observed?: Record<string, [string, string]>;
  packages: Array<{ name: string; before: string; after: string; manager?: string; arch?: string }>;
};
export type Fleet = FleetSummary & { hosts: FleetHost[] };
export type CreateFleet = { id: string; groups: string[][]; size: number };
export type FleetCommand = {
  pool?: string;
  version: number; action: 'preview' | 'execute' | 'rollback' | 'freeze'; confirmation?: string; reason?: string;
};
const root = '/api/v1/patches/fleets';
async function request<T>(path: string, signal: AbortSignal, body?: CreateFleet | FleetCommand): Promise<T> {
  const fallback = body ? '提交结果未确认，请刷新计划核对，勿重复执行' : '多机计划读取失败';
  const response = await apiFetch(root + path, {
    cache: 'no-store', signal: AbortSignal.any([signal, AbortSignal.timeout(15_000)]),
    ...(body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {}),
  }).catch((error: unknown) => { throw new Error(fallback, { cause: error }); });
  if (!response.ok) {
    const data = await response.json().catch(() => null) as { detail?: unknown } | null;
    throw new ApiError(apiErrorMessage(data?.detail, fallback), response.status);
  }
  return response.json() as Promise<T>;
}

export const getFleetHistory = (page: number, signal: AbortSignal) =>
  request<{ items: FleetSummary[]; total: number }>(`?offset=${(page - 1) * 5}&limit=5`, signal);
export const getFleet = (uid: string, signal: AbortSignal) => request<Fleet>(`/${encodeURIComponent(uid)}`, signal);
export const submitFleet = (uid: string, body: CreateFleet | FleetCommand, signal: AbortSignal) =>
  request<Fleet>(uid ? `/${encodeURIComponent(uid)}/commands` : '', signal, body);
