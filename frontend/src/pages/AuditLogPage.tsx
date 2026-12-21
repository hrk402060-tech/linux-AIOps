import { formatPlatformDateTime } from '../utils/platformPreferences';
import { Button, DatePicker, Input, Select, Skeleton, Space, Table, Tag } from 'antd';
import dayjs from 'dayjs';
import { RefreshCw, Search } from 'lucide-react';

import { getAuditLog, type AuditLogEntry } from '../api/audit-log';
import { ResourceFailure } from '../components/ResourceFailure';
import { usePageState, useResource } from '../hooks/useResource';

const sources: Record<string, string> = { event_disposition: '事件处置', asset_cleanup: '资产清理', asset_lifecycle: '资产生命周期', vulnerability_disposition: '漏洞处置', report: '报告操作', ai_command_approval: 'AI 命令审批', ai_provider_config: 'AI 模型配置', alert_notification: '告警通知', kubernetes_cluster: 'Kubernetes 集群' };
const sourceOptions = Object.entries(sources).map(([value, label]) => ({ value, label }));

export function AuditLogPage() {
  const [page, setPage] = usePageState('audit-log:page', 1);
  const [filters, setFilters] = usePageState<Record<string, string>>('audit-log:filters', {});
  const query = { ...filters, page: String(page), page_size: '20' };
  const { data, loading, refreshing, refresh, error, updatedAt } = useResource(['audit-log', query],
    signal => getAuditLog(new URLSearchParams(query), signal), { staleMs: 5_000, maxAgeMs: 30_000, pollMs: 20_000 });
  const filter = (key: string, value?: string) => {
    setPage(1); setFilters((current) => { const next = { ...current }; if (value) next[key] = value; else delete next[key]; return next; });
  };
  return <section>
    <div className="page-heading"><div><h1>统一审计日志</h1></div><Button aria-label="刷新审计日志" icon={<RefreshCw size={17} />}
      loading={loading || refreshing} onClick={() => void refresh()} /></div>
    <Space wrap style={{ marginBottom: 16 }}>
      <Select allowClear aria-label="审计来源" value={filters.source} placeholder="全部来源" style={{ width: 180 }} options={sourceOptions} onChange={(value) => filter('source', value)} />
      <Input allowClear aria-label="审计操作人" defaultValue={filters.operator} prefix={<Search size={16} />} placeholder="搜索操作人" style={{ width: 200 }} onPressEnter={(event) => filter('operator', event.currentTarget.value.trim())} onClear={() => filter('operator')} />
      <Input allowClear aria-label="审计动作" defaultValue={filters.action} placeholder="精确动作标识" style={{ width: 180 }} onPressEnter={(event) => filter('action', event.currentTarget.value.trim())} onClear={() => filter('action')} />
      <DatePicker.RangePicker value={filters.since && filters.until ? [dayjs(filters.since), dayjs(filters.until)] : null}
        onChange={(dates) => { filter('since', dates?.[0]?.startOf('day').toISOString()); filter('until', dates?.[1]?.endOf('day').toISOString()); }} />
    </Space>
    <ResourceFailure title="审计日志" error={error} retained={!!data} updatedAt={updatedAt} refresh={refresh} />
    <div className="table-frame"><Table<AuditLogEntry> rowKey="id" dataSource={data?.items} scroll={{ x: 1050 }}
      locale={data ? undefined : { emptyText: loading ? <Skeleton active /> : null }}
      pagination={data ? { current: page, pageSize: 20, total: data.total, showSizeChanger: false, onChange: setPage } : false} columns={[
      { title: '来源', dataIndex: 'source', width: 140, render: (value: string) => <Tag>{sources[value] ?? value}</Tag> },
      { title: '动作', dataIndex: 'action', width: 150 }, { title: '对象', dataIndex: 'target' },
      { title: '详情', dataIndex: 'detail' }, { title: '操作人', dataIndex: 'operator', width: 150 },
      { title: '时间', dataIndex: 'occurred_at', width: 180, render: (value: string) => formatPlatformDateTime(value) },
    ]} /></div>
  </section>;
}
