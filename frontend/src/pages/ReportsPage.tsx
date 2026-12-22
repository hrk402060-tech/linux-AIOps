import { platformDateTimeOptions } from '../utils/platformPreferences';
import { useMemo, useState } from 'react';
import { Button, Empty, Input, message, Select, Table, Tag, Tooltip } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { Download, Eye, FileOutput, RefreshCw, Repeat2, Search } from 'lucide-react';

import { createReport, downloadReport, getReports, retryReport } from '../api/reports';
import { getScanTasks } from '../api/scan-tasks';
import { ReportCreateDrawer } from '../components/ReportCreateDrawer';
import { ReportPreviewDrawer } from '../components/ReportPreviewDrawer';
import type { ReportCreate, ReportFormat, ReportStatus, ScanReport } from '../types/report';
import { usePageState, useResource } from '../hooks/useResource';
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

export function ReportsPage({ canReadTasks = true }: { canReadTasks?: boolean } = {}) {
  const reports = useResource(['reports'], getReports, { maxAgeMs: 60_000, pollMs: 30_000 });
  const history = useResource(['tasks', 'active'], () => getScanTasks(), { enabled: canReadTasks, staleMs: 5000, maxAgeMs: 60_000 });
  const items = reports.data ?? [];
  const scans = history.data?.filter(item => item.status === 'completed') ?? [];
  const { loading, refresh: load } = reports;
  const [submitting, setSubmitting] = useState(false);
  const [query, setQuery] = usePageState('reports:query', '');
  const [format, setFormat] = usePageState<ReportFormat | 'all'>('reports:format', 'all');
  const [status, setStatus] = usePageState<ReportStatus | 'all'>('reports:status', 'all');
  const [assetId, setAssetId] = usePageState('reports:asset', 'all');
  const [page, setPage] = usePageState('reports:page', 1);
  const [createOpen, setCreateOpen] = useState(false);
  const [selected, setSelected] = useState<ScanReport | null>(null);
  const [messageApi, contextHolder] = message.useMessage();

  const assets = useMemo(() => Array.from(new Map(
    items.flatMap((item) => item.asset_snapshot).filter((item) => item.id)
      .map((item) => [item.id as string, item]),
  ).values()), [items]);
  const filtered = useMemo(() => items.filter((item) => {
    const keyword = query.trim().toLowerCase();
    const content = (item.scan_task_name + ' ' + item.asset_snapshot
      .map((asset) => (asset.name ?? '') + ' ' + (asset.host ?? '')).join(' ')).toLowerCase();
    return (!keyword || content.includes(keyword)) && (format === 'all' || item.format === format)
      && (status === 'all' || item.status === status)
      && (assetId === 'all' || item.asset_snapshot.some((asset) => asset.id === assetId));
  }), [assetId, format, items, query, status]);
  const create = async (payload: ReportCreate) => {
    setSubmitting(true);
    try {
      await createReport(payload);
      messageApi.success('报告已生成');
      setCreateOpen(false);
      await load();
    } catch (error) {
      messageApi.error(error instanceof Error ? error.message : '生成失败');
    } finally {
      setSubmitting(false);
    }
  };
  const retry = async (item: ScanReport) => {
    try {
      await retryReport(item.id);
      messageApi.success('报告已重新生成');
      await load();
    } catch (error) {
      messageApi.error(error instanceof Error ? error.message : '重试失败');
    }
  };

  const columns: ColumnsType<ScanReport> = [
    { title: '扫描报告', key: 'name', render: (_, item) => <div className="asset-identity"><span><FileOutput size={17} /></span><div><strong>{item.scan_task_name}</strong><small>{item.asset_snapshot.map((asset) => asset.name).join('、')}</small></div></div> },
    { title: '格式', dataIndex: 'format', width: 80, render: (value: ReportFormat) => value.toUpperCase() },
    { title: '状态', dataIndex: 'status', width: 100, render: (value: ReportStatus) => <Tag color={statusColors[value]}>{statusLabels[value]}</Tag> },
    { title: '严重 / 高危', key: 'risk', width: 110, render: (_, item) => (item.vulnerability_summary.critical ?? 0) + ' / ' + (item.vulnerability_summary.high ?? 0) },
    { title: '知识库版本', dataIndex: 'knowledge_version', width: 170, render: (value: string | null) => value ?? '未发布' },
    { title: '生成时间', dataIndex: 'created_at', width: 170, render: formatDate },
    { title: '下载', dataIndex: 'download_count', width: 70 },
    { title: '操作', key: 'actions', width: 120, align: 'right', render: (_, item) => <div className="row-actions">
      <Tooltip title="预览"><Button type="text" aria-label={'预览 ' + item.scan_task_name} icon={<Eye size={16} />} onClick={() => setSelected(item)} /></Tooltip>
      {item.status === 'completed' ? <Tooltip title="下载"><Button type="text" aria-label={'下载 ' + item.scan_task_name} icon={<Download size={16} />} onClick={() => void downloadReport(item).then(load).catch(() => messageApi.error('报告下载失败'))} /></Tooltip> : null}
      {item.status === 'failed' ? <Tooltip title="重试"><Button type="text" aria-label={'重试 ' + item.scan_task_name} icon={<Repeat2 size={16} />} onClick={() => void retry(item)} /></Tooltip> : null}
    </div> },
  ];

  return <section className="reports-page">{contextHolder}
    <div className="page-heading"><div><h1>报告中心</h1></div><Button type="primary" disabled={!history.data} icon={<FileOutput size={17} />} onClick={() => setCreateOpen(true)}>生成报告</Button></div>
    <ResourceFailure title="报告数据" {...reports} retained={!!reports.data} />
    {reports.data && <ResourceFailure title="任务选项" {...history} retained={!!history.data} />}
    <div className={`reports-data-shell${loading ? ' is-loading' : ''}`} hidden={!reports.data && !!reports.error}>
    {reports.data && <div className="metric-band"><div><span>报告总数</span><strong>{items.length}</strong></div><div><span>PDF</span><strong>{items.filter((item) => item.format === 'pdf').length}</strong></div><div><span>Word</span><strong>{items.filter((item) => item.format === 'docx').length}</strong></div><div><span>生成失败</span><strong className="metric-text">{items.filter((item) => item.status === 'failed').length}</strong></div></div>}
    <div className="report-toolbar">
      <Input allowClear prefix={<Search size={16} />} placeholder="搜索任务、资产名或 IP" value={query}
        onChange={(event) => { setPage(1); setQuery(event.target.value); }} />
      <Select value={assetId} onChange={(value) => { setPage(1); setAssetId(value); }}
        options={[{ value: 'all', label: '全部资产' }, ...assets.map((item) => ({ value: item.id, label: (item.name ?? '未知资产') + ' · ' + (item.host ?? '') }))]} />
      <Select value={format} onChange={(value) => { setPage(1); setFormat(value); }}
        options={[{ value: 'all', label: '全部格式' }, { value: 'pdf', label: 'PDF' }, { value: 'docx', label: 'Word' }]} />
      <Select value={status} onChange={(value) => { setPage(1); setStatus(value); }}
        options={[{ value: 'all', label: '全部状态' }, ...Object.entries(statusLabels).map(([value, label]) => ({ value, label }))]} />
      <Tooltip title="刷新"><Button aria-label="刷新" icon={<RefreshCw size={17} />} loading={loading} onClick={() => void load()} /></Tooltip>
    </div>
    <div className="table-frame"><Table rowKey="id" columns={columns} dataSource={filtered} loading={loading}
      pagination={{ current: Math.min(page, Math.ceil(filtered.length / 10) || 1), onChange: setPage, pageSize: 10, showSizeChanger: false }}
      scroll={{ x: 1120 }} locale={{ emptyText: reports.data ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无报告" /> : null }} /></div></div>
    <ReportCreateDrawer open={createOpen} scans={scans} submitting={submitting} onClose={() => setCreateOpen(false)} onSubmit={create} />
    <ReportPreviewDrawer report={items.find(item => item.id === selected?.id) ?? null} onClose={() => setSelected(null)} />
  </section>;
}
