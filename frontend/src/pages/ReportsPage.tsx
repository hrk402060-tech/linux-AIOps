import { platformDateTimeOptions } from '../utils/platformPreferences';
import { useEffect, useRef, useState } from 'react';
import { Button, Empty, Input, message, Select, Table, Tag, Tooltip } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { Download, Eye, FileOutput, RefreshCw, Repeat2, Search } from 'lucide-react';

import { createReport, downloadReport, getReports, retryReport, type ReportPage } from '../api/reports';
import { getScanTasks } from '../api/scan-tasks';
import { ReportCreateDrawer } from '../components/ReportCreateDrawer';
import { ReportPreviewDrawer } from '../components/ReportPreviewDrawer';
import type { ReportCreate, ReportFormat, ReportStatus, ScanReport } from '../types/report';
import { usePageState, useResource } from '../hooks/useResource';
import { usePagedResource } from '../hooks/usePagedResource';
import { denyResource, invalidateResources, resourceGeneration, updateResource } from '../hooks/resourceStore';
import { ApiError } from '../api/client';
import { ResourceFailure } from '../components/ResourceFailure';

const statusLabels: Record<ReportStatus, string> = {
  queued: '排队', generating: '生成中', completed: '完成', failed: '失败',
};
const statusColors: Record<ReportStatus, string> = {
  queued: 'blue', generating: 'processing', completed: 'green', failed: 'red',
};
const formatDate = (value: string | null) => value ? new Intl.DateTimeFormat('zh-CN', platformDateTimeOptions({
  dateStyle: 'medium', timeStyle: 'short',
})).format(new Date(value)) : '暂无';
const accessDenied = (error: Error | null) => !!error && 'status' in error
  && (error.status === 401 || error.status === 403);

export function ReportsPage({ canReadTasks = true, canWrite = true }: { canReadTasks?: boolean; canWrite?: boolean } = {}) {
  const canCreate = canReadTasks && canWrite;
  const inFlight = useRef(new Set<string>());
  const [pending, setPending] = useState<ReadonlySet<string>>(new Set());
  const [query, setQuery] = usePageState('reports:query', '');
  const [format, setFormat] = usePageState<ReportFormat | 'all'>('reports:format', 'all');
  const [status, setStatus] = usePageState<ReportStatus | 'all'>('reports:status', 'all');
  const [assetId, setAssetId] = usePageState('reports:asset', 'all');
  const filters: Record<string, string> = {};
  if (query.trim()) filters.q = query.trim();
  if (format !== 'all') filters.format = format;
  if (status !== 'all') filters.status = status;
  if (assetId !== 'all') filters.asset_id = assetId;
  const reports = usePagedResource(['reports', filters], (page, signal) => getReports(filters, page, signal),
    { volatile: false, maxAgeMs: 60_000, pollMs: 30_000, pageStateKey: 'reports:page' });
  const history = useResource(['tasks', 'active'], () => getScanTasks(), { enabled: canCreate, staleMs: 5000, maxAgeMs: 60_000 });
  const items = reports.data?.items ?? [];
  const assets = reports.data?.assets ?? [];
  const scans = history.data?.filter(item => item.status === 'completed') ?? [];
  const { loading, refresh: load, page, setPage } = reports;
  const total = reports.data?.total;
  useEffect(() => {
    if (total == null || reports.requestedPage !== page) return;
    const last = Math.max(1, Math.ceil(total / 10));
    if (page > last) setPage(last);
  }, [page, total, setPage, reports.requestedPage]);
  const [createOpen, setCreateOpen] = useState(false);
  const [selected, setSelected] = useState<string | null>(null);
  const [messageApi, contextHolder] = message.useMessage();
  const scope = useRef(resourceGeneration());
  const denied = scope.current !== resourceGeneration() || accessDenied(reports.error);
  const allowDrawer = canCreate && !denied && !accessDenied(history.error);
  useEffect(() => {
    if (!allowDrawer) setCreateOpen(false);
    if (denied) setSelected(null);
  }, [denied, allowDrawer]);

  const generate = async (request: ReportCreate | string) => {
    const retry = typeof request === 'string';
    if (denied || !canWrite || (!retry && !allowDrawer)) return;
    const key = retry ? request : 'create';
    if (inFlight.current.has(key)) return;
    inFlight.current.add(key);
    setPending(new Set(inFlight.current));
    const generation = resourceGeneration();
    try {
      const result = await (retry ? retryReport(request) : createReport(request));
      if (generation !== resourceGeneration()) return;
      updateResource<ReportPage>(['reports', filters, page], current => {
        // The post-write refresh can finish before this response is decoded.
        const existing = current.items.find(item => item.id === result.id);
        if (!retry) {
          if (existing || page !== 1 || Object.keys(filters).length || current !== reports.data) return current;
          const summary = { ...current.summary };
          summary.total++;
          summary[result.format]++;
          if (result.status === 'failed') summary.failed++;
          return { ...current, summary, total: current.total + 1, items: [result, ...current.items].slice(0, 10) };
        }
        if (!existing || existing !== items.find(item => item.id === request)) return current;
        const keep = status === 'all' || status === result.status;
        const failed = current.summary.failed + Number(result.status === 'failed') - Number(existing.status === 'failed');
        return { ...current, summary: { ...current.summary, failed }, total: current.total - Number(!keep),
          items: current.items.flatMap(item => item !== existing ? [item] : keep ? [result] : []) };
      });
      if (result.status === 'completed') messageApi.success(retry ? '报告已重新生成' : '报告已生成');
      else if (result.status === 'failed') messageApi.error(retry ? '报告重新生成失败' : '报告生成失败');
      else messageApi.info(result.status === 'queued' ? '报告已排队' : '报告生成中');
      if (!retry) setCreateOpen(false);
    } catch (error) {
      if (generation !== resourceGeneration()) return;
      messageApi.error(error instanceof ApiError ? error.message : retry ? '报告重试失败' : '报告生成失败');
      if (error instanceof ApiError && error.status === 403) {
        setCreateOpen(false);
        setSelected(null);
        const domains = retry ? ['reports'] : ['reports', 'tasks'];
        for (const domain of domains) denyResource(domain, error);
        invalidateResources(domains);
      }
      if (retry && error instanceof ApiError && error.status === 409) void load();
    } finally {
      inFlight.current.delete(key);
      setPending(new Set(inFlight.current));
    }
  };

  const columns: ColumnsType<ScanReport> = [
    { title: '扫描报告', key: 'name', render: (_, item) => <div className="asset-identity"><span><FileOutput size={17} /></span><div><strong>{item.scan_task_name}</strong><small>{item.asset_snapshot.map((asset) => asset.name).join('、')}</small></div></div> },
    { title: '格式', dataIndex: 'format', width: 80, render: (value: ReportFormat) => value.toUpperCase() },
    { title: '状态', dataIndex: 'status', width: 100, render: (value: ReportStatus) => <Tag color={statusColors[value]}>{statusLabels[value]}</Tag> },
    { title: '严重 / 高危', key: 'risk', width: 110, render: (_, item) => (item.vulnerability_summary.critical ?? 0) + ' / ' + (item.vulnerability_summary.high ?? 0) },
    { title: '知识库版本', dataIndex: 'knowledge_version', width: 170, render: (value: string | null) => value ? <Tooltip title={value}><span className="version-ellipsis">{value}</span></Tooltip> : '未发布' },
    { title: '生成时间', dataIndex: 'created_at', width: 170, render: formatDate },
    { title: '下载', dataIndex: 'download_count', width: 70 },
    { title: '操作', key: 'actions', width: 120, align: 'right', render: (_, item) => <div className="row-actions">
      <Tooltip title="预览"><Button type="text" aria-label={'预览 ' + item.scan_task_name} icon={<Eye size={16} />} onClick={() => setSelected(item.id)} /></Tooltip>
      {item.status === 'completed' ? <Tooltip title="下载"><Button type="text" aria-label={'下载 ' + item.scan_task_name} icon={<Download size={16} />} onClick={() => void downloadReport(item).catch(() => messageApi.error('报告下载失败'))} /></Tooltip> : null}
      {canWrite && item.status === 'failed' ? <Tooltip title="重试"><Button type="text" aria-label={'重试 ' + item.scan_task_name} icon={<Repeat2 size={16} />}
        disabled={pending.has(item.id)} loading={pending.has(item.id)} onClick={() => void generate(item.id)} /></Tooltip> : null}
    </div> },
  ];

  return <section className="reports-page">{contextHolder}
    <div className="page-heading"><div><h1>安全报告</h1><p className="page-subtitle">基于已完成的扫描生成可追溯报告，支持 PDF 与 Word 下载。</p></div>{canCreate && <Button type="primary" disabled={denied || !history.data || pending.has('create')} icon={<FileOutput size={17} />} onClick={() => setCreateOpen(true)}>生成报告</Button>}</div>
    {reports.data && <ResourceFailure title="任务选项" {...history} retained={!!history.data} />}
    <div className={`reports-data-shell${loading ? ' is-loading' : ''}`}>
    {reports.data && <div className="metric-band"><div><span>报告总数</span><strong>{reports.data.summary.total}</strong></div><div><span>PDF</span><strong>{reports.data.summary.pdf}</strong></div><div><span>Word</span><strong>{reports.data.summary.docx}</strong></div><div><span>生成失败</span><strong className="metric-text">{reports.data.summary.failed}</strong></div></div>}
    <div className="report-toolbar">
      <Input allowClear maxLength={200} prefix={<Search size={16} />} placeholder="搜索任务、资产名或 IP" value={query}
        onChange={(event) => { setPage(1); setQuery(event.target.value); }} />
      <Select value={assetId} onChange={(value) => { setPage(1); setAssetId(value); }}
        options={[{ value: 'all', label: '全部资产' }, ...assets.map((item) => ({ value: item.id, label: (item.name ?? '未知资产') + ' · ' + (item.host ?? '') }))]} />
      <Select value={format} onChange={(value) => { setPage(1); setFormat(value); }}
        options={[{ value: 'all', label: '全部格式' }, { value: 'pdf', label: 'PDF' }, { value: 'docx', label: 'Word' }]} />
      <Select value={status} onChange={(value) => { setPage(1); setStatus(value); }}
        options={[{ value: 'all', label: '全部状态' }, ...Object.entries(statusLabels).map(([value, label]) => ({ value, label }))]} />
      <Tooltip title="刷新"><Button aria-label="刷新" icon={<RefreshCw size={17} />} loading={loading}
        onClick={() => invalidateResources(['reports'])} /></Tooltip>
    </div>
    <ResourceFailure title="报告数据" {...reports} retained={!!reports.data} />
    <div className="table-frame" hidden={!reports.data && !!reports.error}><Table rowKey="id" columns={columns} dataSource={items} loading={loading}
      pagination={{ current: page, total, onChange: setPage, pageSize: 10, showSizeChanger: false }}
      scroll={{ x: 1120 }} locale={{ emptyText: reports.data ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无报告" /> : null }} /></div></div>
    {allowDrawer && <ReportCreateDrawer open={createOpen} scans={scans} submitting={pending.has('create')} onClose={() => setCreateOpen(false)} onSubmit={generate} />}
    {!denied && <ReportPreviewDrawer reportId={selected} row={items.find(item => item.id === selected)}
      onClose={() => setSelected(null)} />}
  </section>;
}
