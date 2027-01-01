import { ApiError, apiFetch } from './client';

export type RecoveryAction = 'backup' | 'restore' | 'switch' | 'revert';
export type RecoveryPhase = 'ready' | 'prepared' | 'switched' | 'detached' | 'failed';
export interface RecoveryPoint {
  id: string;
  created_at: string;
  tables: number;
  rows: number;
}
export interface RecoveryRequest {
  action: RecoveryAction;
  target: string | null;
}
export interface RecoveryState {
  revision: string;
  phase: RecoveryPhase;
  candidate: string | null;
  previous: string | null;
  requested: RecoveryRequest | null;
  points: RecoveryPoint[];
}
const url = '/api/v1/platform-maintenance/recovery';
const id = (value: unknown): value is string => typeof value === 'string' && /^[0-9a-f]{32}$/.test(value);
const count = (n: number) => Number.isSafeInteger(n) && n >= 0;
const validPoint = (point: RecoveryPoint) => !!point && id(point.id) && typeof point.created_at === 'string'
  && Number.isFinite(Date.parse(point.created_at)) && count(point.tables) && point.tables > 0 && point.tables <= 100000
  && count(point.rows);

function validState(state: RecoveryState): boolean {
  if (!state || !id(state.revision) || !['ready', 'prepared', 'switched', 'detached', 'failed'].includes(state.phase)
    || ![state.candidate, state.previous].every(value => value === null || id(value))
    || !Array.isArray(state.points) || state.points.length > 512 || !state.points.every(validPoint)
    || new Set(state.points.map(point => point.id)).size !== state.points.length) return false;
  if (['ready', 'prepared', 'switched'].includes(state.phase) &&
    ((state.phase === 'prepared') !== !!state.candidate || (state.phase === 'switched') !== !!state.previous)) return false;
  const task = state.requested;
  return task === null || (!!task && (task.action === 'backup' ? task.target === null
    : ['restore', 'switch', 'revert'].includes(task.action) && id(task.target)));
}

export async function getNativeRecovery(signal: AbortSignal): Promise<RecoveryState> {
  const result = await apiFetch(url, { cache: 'no-store', signal: AbortSignal.any([signal, AbortSignal.timeout(10_000)]) });
  if (!result.ok) throw new ApiError(result.status === 403 ? '原生恢复权限已收回'
    : result.status === 409 ? '维护状态冲突或申请已过期，请联系运维核对后刷新。' : '暂时无法读取原生恢复状态', result.status);
  const data = await result.json() as RecoveryState;
  if (!validState(data)) throw new Error('原生恢复状态不完整，请刷新核对。');
  return data;
}

export async function submitRecovery(payload: RecoveryRequest & { revision: string; confirmation: string }): Promise<void> {
  const response = await apiFetch(url, {
    method: 'POST', cache: 'no-store', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
  });
  if (response.status !== 202) throw new ApiError('原生恢复申请未确认', response.status);
}
