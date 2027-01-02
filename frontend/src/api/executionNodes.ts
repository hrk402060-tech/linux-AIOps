import { apiFetch, parseApiResponse } from './client';

export const executionDomain = 'execution';
export const businessKinds = { business: '业务健康', batch: '业务批次' };
export const kinds = { host: '主机资源', service: '服务状态', archive: '归档校验', ...businessKinds };
export const states = { queued: '排队中', running: '执行中', expired: '租约已过期', failed: '未通过', succeeded: '通过', cancelled: '已取消' };
export interface Agent {
  id: string; name: string; pool: string; enabled: boolean; online: boolean; last_seen: string | null;
  capabilities: { services: string[]; archives: string[]; businesses?: string[]; batches?: string[] };
}
export interface RunnerJob {
  id: string; pool: string; kind: keyof typeof kinds; alias: string | null; attempt: number;
  owner: string; node_id: string | null; runner: string | null; state: keyof typeof states;
  result: { memory_percent?: number; disk_percent?: number; load_1m?: number; state?: string; verified?: boolean; bytes?: number;
    http_status?: number; latency_ms?: number; age_seconds?: number; batch_state?: string } | null;
  error: string | null; created_at: string; completed_at: string | null;
}
export interface Inventory { nodes: Agent[]; jobs: RunnerJob[]; active: number; finished: number }
export interface Receipt { id: string; token?: string }
export interface ControlJob {
  id: string; pool: string; worker: string | null; kind: 'review' | 'preview' | 'execute' | 'rollback';
  message: string; state: 'queued' | 'claimed' | 'done' | 'blocked' | 'unknown'; reference: string;
  created_at: string;
}
export interface Controls { workers: { name: string; pool: string }[]; jobs: ControlJob[] }
const root = '/api/v1/execution';

export async function getControls(signal: AbortSignal): Promise<Controls> {
  return parseApiResponse(await apiFetch(`${root}/control`,
    { cache: 'no-store', signal: AbortSignal.any([signal, AbortSignal.timeout(10000)]) }), '控制任务读取失败');
}

export async function getInventory(page: number, signal: AbortSignal): Promise<Inventory> {
  return parseApiResponse(await apiFetch(`${root}?offset=${(page - 1) * 20}&limit=20`,
    { cache: 'no-store', signal: AbortSignal.any([signal, AbortSignal.timeout(10000)]) }), '执行记录读取失败');
}

export async function submitAction(path: string, payload?: object): Promise<Receipt> {
  return parseApiResponse(await apiFetch(root + path, { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: payload ? JSON.stringify(payload) : undefined, signal: AbortSignal.timeout(15000) }), '未能提交，请刷新核对');
}
