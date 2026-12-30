import { useRef, useState } from 'react';
import type { AuthUser, UserRole } from '../api/auth';
import { getAlertTimeline, getExternalAlert } from '../api/externalAlerts';
import { getIncident, getIncidentTickets, getIncidentTimeline, type Incident } from '../api/incidents';
import { canAccessPage } from '../utils/pageAccess';
import { resourceGeneration } from './resourceStore';
import { useResource } from './useResource';

export type IncidentViewer = Pick<AuthUser, 'role' | 'permissions'>;
export type IncidentTarget = Incident | Pick<Incident, 'id' | 'asset_id'>;
const panel = { volatile: true, maxAgeMs: 60_000 };
class Mismatch extends Error {}

// Preserve HTTP status for store invalidation, but never render raw upstream errors.
function section<T>(query: ReturnType<typeof useResource<T>>, fallback: string) {
  const { error } = query;
  if (!error) return query;
  if (error instanceof Mismatch) return { ...query, data: undefined };
  return { ...query, error: new Error(navigator.onLine ? fallback : '当前网络离线，连接恢复后将自动重试') };
}

export function useIncidentTimeline(id: string, role: UserRole, enabled = true) {
  const history = useResource(['incidents', 'timeline', id, role], async signal => {
    const rows = await getIncidentTimeline(id, signal);
    if (rows.some(row => row.incident_id !== id)) throw new Mismatch('时间线与当前故障不匹配。');
    return rows;
  }, { ...panel, enabled });
  return section(history, '故障时间线暂不可用。');
}

function useLinkedAlert(detail: Incident | undefined, user: IncidentViewer) {
  const source = detail?.alert_id ?? '';
  const id = source.startsWith('alert:') ? source.slice(6) : source;
  const permitted = canAccessPage(user, 'alerts');
  const valid = !!id && !id.includes(':');
  const scope = [detail?.id, detail?.asset_id, id, user.role];
  const linked = useResource(['alerts', 'incident', ...scope], async signal => {
    const alert = await getExternalAlert(id, signal);
    if (!detail || alert.id !== id || alert.asset_id !== detail.asset_id
      || (alert.incident_id && alert.incident_id !== detail.id)) {
      throw new Mismatch('关联告警与当前故障不匹配，已禁止恢复验证。');
    }
    return alert;
  }, { ...panel, enabled: valid && permitted });
  const alert = section(linked, '关联告警暂不可用，请刷新重试；不会自动发起验证。');
  const history = useResource(['alerts', 'incident-timeline', ...scope], async signal => {
    const rows = await getAlertTimeline(id, signal);
    if (rows.some(row => row.alert_id !== id)) throw new Mismatch('时间线与当前告警不匹配。');
    return rows;
  }, { ...panel, enabled: !!alert.data });
  const notice = !source ? null : !permitted ? '无权查看关联告警。'
    : !valid ? '关联记录不是外部告警，恢复验证不可用。' : null;
  return { alert, alertHistory: section(history, '关联告警时间线暂不可用。'), notice };
}

export function useIncidentResources(incident: IncidentTarget, user: IncidentViewer) {
  const { id, asset_id } = incident;
  const scope = useRef(resourceGeneration());
  const [requested, setRequested] = useState(false);
  const [refreshVersion, setRefreshVersion] = useState(0);
  const info = useResource(['incidents', 'detail', id, asset_id, user.role], async signal => {
    const result = await getIncident(id, signal);
    if (result.id !== id || result.asset_id !== asset_id) throw new Mismatch('详情与当前故障不匹配。');
    return result;
  }, panel);
  const status = info.error && 'status' in info.error ? info.error.status : null;
  const detail = section(info, status === 404 || status === 410 ? '该故障已不存在或不可访问。'
    : '故障详情加载失败，请刷新重试；当前不可进行恢复验证。');
  const removed = scope.current !== resourceGeneration() || info.error instanceof Mismatch
    || status === 401 || status === 403 || status === 404 || status === 410;
  // A dashboard reference has not yet been verified by the incident API.
  const showTimeline = !removed && ('title' in incident || !!detail.data);
  const history = useIncidentTimeline(id, user.role, showTimeline);
  const { alert, alertHistory, notice } = useLinkedAlert(detail.data, user);
  const ticketList = useResource(['incidents', 'tickets', id, user.role], async signal => {
    const rows = await getIncidentTickets(id, signal);
    if (rows.some(row => row.incident_id !== id)) throw new Mismatch('工单与当前故障不匹配。');
    return rows;
  }, { ...panel, enabled: requested && !!detail.data });
  const tickets = section(ticketList, '关联工单暂不可用。');
  const parts = [detail, history, alert, alertHistory, tickets];
  return {
    detail, history, showTimeline, alert, alertHistory, notice, tickets, removed, refreshVersion,
    loadTickets: () => requested ? void tickets.refresh() : setRequested(true),
    refreshing: parts.some(part => part.loading || part.refreshing),
    refresh: () => {
      setRefreshVersion(version => version + 1);
      for (const part of parts) void part.refresh();
    },
  };
}
