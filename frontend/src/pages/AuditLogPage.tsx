import { formatPlatformDateTime, usePlatformTimezone } from '../utils/platformPreferences';
import { platformDateFilters } from '../utils/platformDateFilters';
import { Button, Input, Select, Skeleton, Space, Table, Tag } from 'antd';
import { RefreshCw, Search, UserRound } from 'lucide-react';

import { getAuditLog, type AuditLogEntry } from '../api/audit-log';
import { PlatformDateRange } from '../components/PlatformDateRange';
import { ResourceFailure } from '../components/ResourceFailure';
import { usePageState } from '../hooks/useResource';
import { usePagedResource } from '../hooks/usePagedResource';

const sources: Record<string, string> = {
  event_disposition: '事件处置', asset_cleanup: '资产清理', asset_lifecycle: '资产生命周期',
  vulnerability_disposition: '漏洞处置', report: '报告操作', ai_command_approval: 'AI 命令审批',
  ai_provider_config: 'AI 模型配置', alert_notification: '告警通知', kubernetes_cluster: 'Kubernetes 集群',
  ssh_host_key: 'SSH 主机密钥', user_management: '用户管理', diagnostic_authorization: '诊断授权',
  recovery_verification: '恢复验证', authentication: '登录认证', platform_setting: '平台设置',
  cmdb_change: '业务服务变更', alert_connector: '告警接入', scan_task_removal: '扫描任务删除',
};
const sourceOptions = Object.entries(sources).map(([value, label]) => ({ value, label }));

function AuditSearch({ filters, apply }: {
  filters: Record<string, string>;
  apply: (changes: Record<string, string | undefined>) => void;
}) {
  const [operator, setOperator] = usePageState('audit-log:operator', filters.operator ?? '');
  const [action, setAction] = usePageState('audit-log:action', filters.action ?? '');
  const pending = operator.trim() !== (filters.operator ?? '') || action.trim() !== (filters.action ?? '');
  const search = () => {
    setOperator(operator.trim());
    setAction(action.trim());
    apply({ operator: operator.trim(), action: action.trim() });
  };
  return <Space>
    <Input allowClear aria-label="审计操作人" value={operator} prefix={<UserRound size={16} />} placeholder="搜索操作人"
      style={{ width: 166 }} onChange={event => setOperator(event.target.value)} onPressEnter={search}
      onClear={() => apply({ operator: undefined })} />
    <Input allowClear aria-label="审计动作" value={action} placeholder="精确动作标识" style={{ width: 160 }}
      onChange={event => setAction(event.target.value)} onPressEnter={search} onClear={() => apply({ action: undefined })} />
    <Button aria-label="查询审计日志" type={pending ? 'primary' : 'default'} icon={<Search size={16} />}
      onClick={search}>查询</Button>
  </Space>;
}

export function AuditLogPage() {
  const [filters, setFilters] = usePageState<Record<string, string>>('audit-log:filters', {});
  const query = platformDateFilters(filters, usePlatformTimezone());
  const list = usePagedResource(['audit-log', query],
    (next, signal) => getAuditLog(new URLSearchParams({ ...query, page: String(next), page_size: '20' }), signal),
    { staleMs: 5_000, maxAgeMs: 30_000, pollMs: 20_000, volatile: false, pageStateKey: 'audit-log:page' });
  const { data, loading, refreshing, refresh, page, setPage } = list;
  const filter = (changes: Record<string, string | undefined>) => {
    setPage(1);
    setFilters(current => {
      const next = { ...current };
      for (const [key, value] of Object.entries(changes)) {
        if (value) next[key] = value; else delete next[key];
      }
      return next;
    });
  };
  return <section>
    <div className="page-heading"><div><h1>统一审计日志</h1><p className="page-subtitle">集中检索登录、管理、诊断与报告等操作记录。</p></div><Button aria-label="刷新审计日志" icon={<RefreshCw size={17} />}
      loading={loading || refreshing} onClick={() => void refresh()} /></div>
    <Space wrap style={{ marginBottom: 16 }}>
      <Select allowClear aria-label="审计来源" value={filters.source} placeholder="全部来源" style={{ width: 160 }} options={sourceOptions} onChange={source => filter({ source })} />
      <AuditSearch filters={filters} apply={filter} />
      <PlatformDateRange filters={filters} setFilters={setFilters} onResetPage={() => setPage(1)} />
    </Space>
    <ResourceFailure title="审计日志" {...list} retained={!!data} />
    <div className="table-frame"><Table<AuditLogEntry> rowKey="id" dataSource={data?.items} scroll={{ x: 940 }}
      locale={data ? undefined : { emptyText: loading ? <Skeleton active /> : null }}
      pagination={data ? { current: page, pageSize: 20, total: data.total, showSizeChanger: false, onChange: setPage } : false} columns={[
      { title: '来源', dataIndex: 'source', width: 140, render: (value: string) => <Tag>{sources[value] ?? value}</Tag> },
      { title: '动作', dataIndex: 'action', width: 150 }, { title: '对象', dataIndex: 'target' },
      { title: '详情', dataIndex: 'detail' }, { title: '操作人', dataIndex: 'operator', width: 150 },
      { title: '时间', dataIndex: 'occurred_at', width: 180, render: (value: string) =>
        !value || value.startsWith('0001-01-01T') ? '时间未知' : formatPlatformDateTime(value) },
    ]} /></div>
  </section>;
}
