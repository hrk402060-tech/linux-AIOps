import { useCallback, useEffect, useRef, useState } from 'react';
import {
  getAlertAnalyses, getAlertTimeline, getExternalAlert, getExternalAlerts,
  type AlertAnalysis, type AlertTimelineEntry, type ExternalAlert, type ExternalAlertSummary,
} from '../../api/externalAlerts';
import { isActiveDiagnosticJob } from './DiagnosticJobTag';
import { useViewVisible } from '../../hooks/useResource';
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
  timeline: AlertTimelineEntry[];
  analyses: AlertAnalysis[];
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

export function useExternalAlertData(filters: Record<string, string>, pageStateKey: string | null, onError: (text: string) => void) {
  const list = usePagedResource(['alerts', 'list', filters], async (next, signal) => {
    const result = await getExternalAlerts({ ...filters, offset: String((next - 1) * 20), limit: '20' }, signal);
    return { items: result.items.map(alertSummary), total: result.total, summary: result.summary };
  }, { staleMs: 10_000, maxAgeMs: 60_000, pollMs: 30_000, volatile: false, pageStateKey });
  const { data, error, refresh: load } = list;
  const authoritative = !!data && !error && list.page === list.requestedPage;
  const [detail, setDetail] = useState<AlertDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailAuthoritative, setDetailAuthoritative] = useState(false);
  const detailGeneration = useRef(0);
  const detailPending = useRef<{ key: string; request: Promise<void> } | null>(null);
  const detailRef = useRef(detail);
  const errorRef = useRef(onError);
  errorRef.current = onError;
  detailRef.current = detail;
  useEffect(() => () => {
    detailGeneration.current += 1;
    detailPending.current = null;
  }, []);
  const showDetail = useCallback((item: { id: string; asset_id?: string }, requestedPage?: number): Promise<void> => {
    const analysisPage = requestedPage ?? (detailRef.current?.alert.id === item.id ? detailRef.current.analysisPage : 1);
    const key = JSON.stringify([item.id, item.asset_id, analysisPage]);
    if (detailPending.current?.key === key) return detailPending.current.request;
    const generation = ++detailGeneration.current;
    if (detailRef.current?.alert.id !== item.id || (item.asset_id && detailRef.current?.alert.asset_id !== item.asset_id)) {
      detailRef.current = null;
      setDetail(null);
    }
    setDetailAuthoritative(false);
    setDetailLoading(true);
    const request = (async () => {
      try {
        const [alert, timeline, analyses] = await Promise.all([
          getExternalAlert(item.id), getAlertTimeline(item.id), getAlertAnalyses(item.id, (analysisPage - 1) * 20, 20),
        ]);
        if (generation === detailGeneration.current) {
          if (alert.id !== item.id || (item.asset_id && alert.asset_id !== item.asset_id)) {
            detailRef.current = null;
            setDetail(null);
            throw new Error('告警与所选目标不匹配，请返回服务监控刷新');
          }
          setDetail({ alert, timeline, analyses, analysisPage });
          setDetailAuthoritative(true);
        }
      } catch (error) {
        if (generation === detailGeneration.current) {
          setDetailAuthoritative(false);
          if (error instanceof Error && 'status' in error && [403, 404].includes(Number(error.status))) {
            detailRef.current = null;
            setDetail(null);
          }
          errorRef.current(error instanceof Error ? error.message : '告警详情加载失败');
        }
      } finally {
        if (generation === detailGeneration.current) {
          setDetailLoading(false);
          detailPending.current = null;
        }
      }
    })();
    detailPending.current = { key, request }; return request;
  }, []);
  const closeDetail = useCallback(() => {
    detailGeneration.current += 1;
    detailPending.current = null;
    setDetailLoading(false);
    setDetailAuthoritative(false);
    setDetail(null);
  }, []);
  const refreshDetail = useCallback(async () => {
    const current = detailRef.current;
    if (current) {
      detailGeneration.current += 1;
      detailPending.current = null;
    }
    if (current) await showDetail(current.alert);
  }, [showDetail]);
  const refresh = useCallback(async () => {
    await Promise.all([load(), refreshDetail()]);
  }, [load, refreshDetail]);
  const active = !!data?.items.some((item) => isActiveDiagnosticJob(item.latest_job)) || isActiveDiagnosticJob(detail?.alert.latest_job);
  useDiagnosticPolling(active, refresh);
  return {
    ...list, detail, authoritative, detailLoading, detailAuthoritative,
    load, refresh, refreshDetail, showDetail, closeDetail,
  };
}
