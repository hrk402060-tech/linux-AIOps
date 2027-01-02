import type { HttpProbe, ProbeResult } from './probes';

export type ResultSummary = Pick<ProbeResult, 'status' | 'checked_at' | 'latency_ms' | 'http_status' | 'error_code'>;
export type ProbeRow = Pick<HttpProbe, 'id' | 'name' | 'service_name' | 'asset_name' | 'url' | 'method' | 'expected_status'
  | 'current_status' | 'current_reason_code' | 'enabled' | 'schedule' | 'targets'> & { latest_result: ResultSummary | null };

// Both navigation and the page must omit history evidence and config snapshots from shared data.
function displayRow(row: HttpProbe): ProbeRow {
  const { id, name, service_name, asset_name, url, method, expected_status, current_status, current_reason_code, enabled } = row;
  const last = row.latest_result;
  const latest_result = last && { status: last.status, checked_at: last.checked_at,
    latency_ms: last.latency_ms, http_status: last.http_status, error_code: last.error_code };
  return { id, name, service_name, asset_name, url, method, expected_status,
    current_status, current_reason_code, enabled, latest_result, schedule: row.schedule, targets: row.targets };
}

export function probeListSummary(response: { total: number; items: HttpProbe[] }) {
  return { total: response.total, items: response.items.map(displayRow) };
}
