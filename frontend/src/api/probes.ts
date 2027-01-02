import { apiFetch, parseApiResponse } from './client';

export type ProbeTargetsSpec = { kind: 'members'; asset_ids: string[] }
  | { kind: 'vip'; addresses: string[]; approved: boolean };
export type EndpointResult = Pick<ProbeResult, 'status' | 'http_status' | 'latency_ms' | 'error_code'> & {
  address: string;
};

export interface ProbeResult {
  id: string;
  probe_id: string;
  status: 'healthy' | 'unhealthy' | 'error';
  http_status: number | null;
  latency_ms: number | null;
  checked_at: string;
  error_message: string | null;
  error_code: string | null;
  config_snapshot: { url: string; method: 'GET' | 'HEAD'; expected_status: number;
    trigger?: 'schedule' | 'manual'; address?: string; endpoints?: EndpointResult[] };
  operator_username: string;
  trace_id: string;
  business_id: string;
  application_id: string;
  service_id: string;
  asset_id: string;
  api_id: string | null;
  url: string;
  method: 'GET' | 'HEAD';
  expected_status: number;
}

export type ProbeCurrentStatus = 'healthy' | 'failed' | 'stale' | 'unobserved' | 'disabled' | 'unknown';

export interface ProbeSchedule {
  version: number;
  interval_minutes: number | null;
  next_at: string | null;
  last_at?: string | null;
  last_status: 'pending' | 'running' | 'healthy' | 'unhealthy' | 'error' | 'blocked' | 'off';
}

export interface HttpProbe {
  id: string;
  name: string;
  service_id: string;
  service_name: string;
  asset_id: string;
  asset_name: string;
  api_id: string | null;
  url: string;
  method: 'GET' | 'HEAD';
  expected_status: number;
  timeout_seconds: number;
  enabled: boolean;
  created_at: string;
  latest_result: ProbeResult | null;
  current_status: ProbeCurrentStatus;
  current_reason_code?: string | null;
  schedule?: ProbeSchedule | null;
  targets?: { kind: 'members' | 'vip'; count: number } | null;
}

export interface ProbeCreate {
  targets?: ProbeTargetsSpec;
  name: string;
  service_id: string;
  asset_id: string;
  api_id?: string | null;
  url: string;
  method: 'GET' | 'HEAD';
  expected_status: number;
  timeout_seconds: number;
}

export interface ProbePolicy {
  allowed_cidrs: string[];
  configured?: boolean;
  source?: string;
  updated_at?: string | null;
}

const endpoint = '/api/v1/probes';
export function getProbePolicy(): Promise<ProbePolicy> {
  return request(`${endpoint}/policy`);
}
export function updateProbePolicy(allowedCidrs: string): Promise<ProbePolicy> {
  return request(`${endpoint}/policy`, {
    method: 'PUT',
    body: JSON.stringify({ allowed_cidrs: allowedCidrs }),
  });
}
function request<T>(url: string, options?: RequestInit): Promise<T> {
  return apiFetch(url, {
    ...options,
    headers: options?.body ? { 'Content-Type': 'application/json' } : undefined,
    signal: options?.signal ? AbortSignal.any([options.signal, AbortSignal.timeout(20_000)]) : AbortSignal.timeout(20_000),
  }).then((response) => parseApiResponse<T>(response, '拨测请求失败'));
}
export function getProbes(serviceId?: string, page = 1, signal?: AbortSignal): Promise<{ items: HttpProbe[]; total: number }> {
  const params = new URLSearchParams({ offset: String((page - 1) * 10), limit: '10' });
  if (serviceId) params.set('service_id', serviceId);
  type ListItem = Omit<HttpProbe, 'enabled' | 'latest_result' | 'current_status'> & {
    status: string;
    current_status?: ProbeCurrentStatus;
    latest_run: ProbeResult | null;
  };
  return request<{ total: number; items: ListItem[] }>(`${endpoint}?${params}`, { signal }).then((data) => ({
    total: data.total,
    items: data.items.map((item) => ({
      ...item,
      enabled: item.status === 'active',
      current_status: item.current_status ?? (item.status === 'active' ? 'unknown' : 'disabled'),
      latest_result: item.latest_run
        ? { ...item.latest_run, ...item.latest_run.config_snapshot, error_message: item.latest_run.error_code }
        : null,
    })),
  }));
}
export function createProbe(payload: ProbeCreate): Promise<HttpProbe> {
  return request(endpoint, { method: 'POST', body: JSON.stringify(payload) });
}
export function updateProbe(id: string, enabled: boolean): Promise<HttpProbe> {
  return request(`${endpoint}/${id}`, { method: 'PATCH', body: JSON.stringify({ status: enabled ? 'active' : 'disabled' }) });
}
export function runProbe(id: string): Promise<ProbeResult> {
  return request(`${endpoint}/${id}/run`, { method: 'POST' });
}
export function saveProbeSchedule(id: string, intervalMinutes: number | null, version: number): Promise<ProbeSchedule> {
  return request(`${endpoint}/${encodeURIComponent(id)}/schedule`, {
    method: 'PUT', body: JSON.stringify({ interval_minutes: intervalMinutes, expected_version: version }),
  });
}
export async function getProbeResults(id: string, page = 1, signal?: AbortSignal): Promise<{ items: ProbeResult[]; total: number }> {
  const data = await request<{ total: number; items: ProbeResult[] }>(
    `${endpoint}/${encodeURIComponent(id)}/runs?offset=${(page - 1) * 10}&limit=10`, { signal });
  if (!Number.isSafeInteger(data.total) || data.total < data.items.length || data.items.length > 10
    || data.items.some(item => item.probe_id !== id)) throw new Error('检查记录与当前目标不匹配');
  return {
    total: data.total,
    items: data.items.map(({ config_snapshot, ...item }) => ({
      ...item, config_snapshot, url: config_snapshot.url, method: config_snapshot.method,
      expected_status: config_snapshot.expected_status, error_message: item.error_code,
    })),
  };
}
