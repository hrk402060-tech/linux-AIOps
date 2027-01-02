import { apiFetch, parseApiResponse } from './client';

export const kinds = { health: '平台调度健康检查', backup_receipt: '备份复验回执核对', manual: '人工核验', asset_group: '批量资产分组',
  distributed: '节点业务检查' };
export const states = { passed: '已通过', ready: '待核验', failed: '未通过', blocked: '等待前置', skipped: '已跳过' };
export const statuses = { draft: '未运行', waiting: '待核验', failed: '有失败', completed: '已完成', cancelled: '已终止',
  failed_final: '执行失败', rolled_back: '已回退', rollback_conflict: '回退冲突' };
export interface Step {
  id: string; label: string; kind: keyof typeof kinds; depends_on: string[];
  when?: 'success' | 'failure'; asset_ids?: string[]; group_name?: string | null;
  task?: { kind: 'business' | 'batch'; pool: string; alias: string; auto_collect?: boolean } | null;
}
export interface Target { id: string; host: string; name: string; group_name: string; revision: string }
export interface Batch {
  status: 'applied' | 'rolled_back' | 'conflict';
  before: Target[]; after: Target[]; at: string; actor: string;
  reverted_at?: string | null; reverted_by?: string | null;
}
export const hasBranches = (steps: Step[]) => steps.some(step => step.kind === 'asset_group' || step.kind === 'distributed' || step.when === 'failure');
export interface Definition { id: string; name: string; steps: Step[] }
export interface Run {
  number: number;
  status: Exclude<keyof typeof statuses, 'draft'>;
  states: Record<string, keyof typeof states>;
  jobs?: Record<string, string>;
  started_at: string;
  started_by: string;
  stopped_at: string | null;
  stopped_by: string | null;
  batch?: Batch | null;
  events: { step_id: string; passed: boolean; message: string; actor: string; at: string }[];
}
export interface Workflow extends Definition { version: number; run: Run | null }
export interface Listing { total: number; items: { id: string; name: string; status: keyof typeof statuses }[] }
export interface Command { action: 'start' | 'reject' | 'confirm' | 'retry' | 'cancel' | 'apply' | 'collect';
  step_id?: string; targets?: Target[] }
export const workflowDomain = 'automation-workflows';
const root = `/api/v1/${workflowDomain}`;

export async function getWorkflowData<T>(path: string, signal: AbortSignal): Promise<T> {
  const response = await apiFetch(`${root}${path}`, {
    signal: AbortSignal.any([signal, AbortSignal.timeout(10000)]), cache: 'no-store',
  });
  return parseApiResponse<T>(response, '流程数据读取失败');
}

export async function submitWorkflow(path: string, payload: Definition | (Command & { version: number })): Promise<Workflow> {
  const response = await apiFetch(`${root}${path}`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
  });
  return parseApiResponse<Workflow>(response, '流程未能提交，请刷新核对');
}
