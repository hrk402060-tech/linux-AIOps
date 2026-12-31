import { useCallback, useEffect, useRef, useState } from 'react';
import {
  getAlertAnalyses, getAlertTimeline, getExternalAlert, getExternalAlerts,
  type AlertAnalysis, type AlertTimelineEntry, type ExternalAlert, type ExternalAlertSummary,
} from '../../api/externalAlerts';
import { isActiveDiagnosticJob } from './DiagnosticJobTag';
import { useResource, useViewVisible } from '../../hooks/useResource';
import { resourceGeneration } from '../../hooks/resourceStore';
import { usePagedResource } from '../../hooks/usePagedResource';

export function alertSummary(row: ExternalAlertSummary) {
  const { id, connector_id, connector_name, title, severity, status, asset_id, asset_name, incident_id, occurrence_count,
    received_at, latest_job: job, latest_analysis: analysis } = row;
  return { id, connector_id, connector_name, title, severity, status, asset_id, asset_name, incident_id, occurrence_count,
    received_at, latest_job: job && { status: job.status, display_status: job.display_status,
      cancellation_requested_at: job.cancellation_requested_at, last_error_code: job.last_error_code },
    latest_analysis: analysis && { status: analysis.status, error_code: analysis.error_code } };
}
export type AlertRow = ReturnType<typeof alertSummary>;

export interface AlertDetail {
  alert: ExternalAlert;
  timeline?: AlertTimelineEntry[];
  analyses?: AlertAnalysis[];
  analysisPage: number;
}

export function useDiagnosticPolling(active: boolean, refresh: () => Promise<void>) {
  const visible = useViewVisible();
  const callback = useRef(refresh);
  callback.current = refresh;
  useEffect(() => {
    if (!active || !visible) return;
    let stopped = false;
    let pending = false;
    const run = async () => {
      if (stopped || pending || !navigator.onLine || document.visibilityState !== 'visible') return;
      pending = true;
      try { await callback.current(); }
      finally { pending = false; }
    };
    const onVisibility = () => { if (document.visibilityState === 'visible') void run(); };
    const timer = window.setInterval(() => void run(), 5000);
    document.addEventListener('visibilitychange', onVisibility);
    return () => { stopped = true; window.clearInterval(timer); document.removeEventListener('visibilitychange', onVisibility); };
  }, [active, visible]);
}

type Target = { id: string; asset_id?: string };
type Selection = Target & { generation: number };
const revoked = (error: Error | null) => error && 'status' in error && [401, 403, 404, 410].includes(Number(error.status));
const wrongTarget = () => Object.assign(new Error('告警与所选目标不匹配，请返回服务监控刷新'), { status: 404 });

function useDetailSections(target: Selection | null) {
  const id = target?.id ?? '';
  const key = ['alerts', 'detail', id, target?.asset_id];
  const policy = { enabled: !!target, volatile: true, staleMs: 10_000, maxAgeMs: 60_000 };
  const main = useResource([...key, 'main'], async signal => {
    const row = await getExternalAlert(id, signal);
    if (row.id !== id || (target?.asset_id && row.asset_id !== target.asset_id)) throw wrongTarget();
    return row;
  }, policy);
  const timeline = useResource([...key, 'timeline'], async signal => {
    const rows = await getAlertTimeline(id, signal);
    if (rows.some(row => row.alert_id !== id)) throw wrongTarget();
    return rows;
  }, policy);
  const history = usePagedResource([...key, 'history'], async (page, signal) => {
    const rows = await getAlertAnalyses(id, (page - 1) * 20, 20, undefined, signal);
    if (rows.some(row => row.alert_id !== id || (target?.asset_id && row.asset_id !== target.asset_id))) throw wrongTarget();
    return rows;
  }, policy);
  return { main, timeline, history };
}

function useDetailView(listError: Error | null, onError: (text: string) => void) {
  const [selection, select] = useState<Selection | null>(null);
  const visible = useViewVisible();
  const target = visible && !revoked(listError) && selection?.generation === resourceGeneration() ? selection : null;
  const sections = useDetailSections(target);
  const { main, timeline, history } = sections;
  const blocked = [main.error, timeline.error, history.error, listError].find(revoked);
  const detail: AlertDetail | null = target && main.data && !blocked ? {
    alert: main.data, timeline: timeline.data, analyses: history.data, analysisPage: history.page,
  } : null;
  const detailLoading = [main, timeline, history].some(query => query.loading || query.refreshing);
  const detailAuthoritative = !!detail && !detailLoading && history.page === history.requestedPage
    && [main, timeline, history].every(query => query.data !== undefined && !query.error);
  const latest = useRef({ target, sections, onError });
  latest.current = { target, sections, onError };
  const closeDetail = useCallback(() => select(null), []);
  useEffect(() => {
    if (selection && (!target || blocked)) {
      closeDetail();
      if (visible && selection.generation === resourceGeneration() && blocked) latest.current.onError(blocked.message);
    }
  }, [selection, target, blocked, closeDetail, visible]);
  const refreshDetail = useCallback(async () => {
    const { target, sections } = latest.current;
    if (target && target.generation === resourceGeneration()) {
      await Promise.all([sections.main.refresh(), sections.timeline.refresh(), sections.history.refresh()]);
    }
  }, []);
  const showDetail = useCallback(async (item: Target, page?: number) => {
    const { target, sections } = latest.current;
    if (!target || target.id !== item.id || (item.asset_id && (target.asset_id ?? sections.main.data?.asset_id) !== item.asset_id)) {
      select({ id: item.id, asset_id: item.asset_id, generation: resourceGeneration() });
    } else if (page !== undefined) {
      sections.history.setPage(page);
    } else await refreshDetail();
  }, [refreshDetail]);
  return { detail, detailOpen: !!target && !blocked, sections, detailLoading, detailAuthoritative,
    closeDetail, showDetail, refreshDetail };
}

export function useExternalAlertData(filters: Record<string, string>, pageStateKey: string | null, onError: (text: string) => void) {
  const list = usePagedResource(['alerts', 'list', filters], async (next, signal) => {
    const result = await getExternalAlerts({ ...filters, offset: String((next - 1) * 20), limit: '20' }, signal);
    return { items: result.items.map(alertSummary), total: result.total, summary: result.summary };
  }, { staleMs: 10_000, maxAgeMs: 60_000, pollMs: 30_000, volatile: false, pageStateKey });
  const { data, error, refresh: load } = list;
  const authoritative = !!data && !error && list.page === list.requestedPage;
  const view = useDetailView(error, onError);
  const { detail, refreshDetail } = view;
  const refresh = useCallback(async () => {
    await Promise.all([load(), refreshDetail()]);
  }, [load, refreshDetail]);
  const active = !!data?.items.some((item) => isActiveDiagnosticJob(item.latest_job)) || isActiveDiagnosticJob(detail?.alert.latest_job);
  useDiagnosticPolling(active, refresh);
  return {
    ...list, ...view, authoritative, load, refresh,
  };
}
