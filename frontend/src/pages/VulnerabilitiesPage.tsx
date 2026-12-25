import { useEffect, useState } from 'react';
import { Button, Empty, Input, message, Pagination, Select, Skeleton, Table, Tag, Tooltip } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { ClipboardCheck, Eye, FileWarning, RefreshCw, Search } from 'lucide-react';

import { getAssets } from '../api/assets';
import { getVulnerabilities, updateVulnerabilityDisposition } from '../api/vulnerabilities';
import { VulnerabilityDetailDrawer } from '../components/VulnerabilityDetailDrawer';
import { VulnerabilityDispositionModal } from '../components/VulnerabilityDispositionModal';
import { usePageState, useResource } from '../hooks/useResource';
import { ResourceFailure } from '../components/ResourceFailure';
import { vulnerabilitySeverityColors, vulnerabilitySeverityLabels } from '../types/vulnerability';
import type {
  VulnerabilityConclusion, VulnerabilityDispositionFilter, VulnerabilityDispositionUpdate,
  VulnerabilityFinding, VulnerabilitySeverity,
} from '../types/vulnerability';

const dispositionLabels: Record<VulnerabilityDispositionFilter, string> = {
  active: '当前待处理', all: '全部历史', open: '待处理',
  pending_verification: '待复扫验证', fixed: '已修复', ignored: '已忽略',
  risk_accepted: '风险接受',
};
export function VulnerabilitiesPage({ initialAssetId = null, initialQuery = '', initialDisposition = 'active', canReadAssets = true }: {
  canReadAssets?: boolean;
  initialAssetId?: string | null; initialQuery?: string; initialDisposition?: VulnerabilityDispositionFilter;
}) {
  const stateKey = (field: string) => initialAssetId || initialQuery ? null : `findings:${field}`;
  const [query, setQuery] = usePageState(stateKey('draft'), initialQuery);
  const [applied, setApplied] = usePageState(stateKey('query'), initialQuery);
  const [assetId, setAssetId] = usePageState(stateKey('asset'), initialAssetId ?? 'all');
  const [severity, setSeverity] = usePageState<VulnerabilitySeverity | 'all'>(stateKey('severity'), 'all');
  const [conclusion, setConclusion] = usePageState<VulnerabilityConclusion | 'all'>(stateKey('conclusion'), 'all');
  const [disposition, setDisposition] = usePageState(stateKey('disposition'), initialDisposition);
  const [submitting, setSubmitting] = useState(false);
  const [page, setPage] = usePageState(stateKey('page'), 1);
  const [selected, setSelected] = useState<VulnerabilityFinding | null>(null);
  const [disposing, setDisposing] = useState<VulnerabilityFinding | null>(null);
  const [messageApi, contextHolder] = message.useMessage();

  const filters = {
    query: applied || undefined, assetId: assetId === 'all' ? undefined : assetId,
    severity: severity === 'all' ? undefined : severity,
    conclusion: conclusion === 'all' ? undefined : conclusion, disposition, page, pageSize: 10,
  };
  const list = useResource(['findings', filters], () => getVulnerabilities(filters), { maxAgeMs: 60_000 });
  const choices = useResource(['assets', 'active'], signal => getAssets('active', signal), { enabled: canReadAssets });
  const { data, loading, refresh: load } = list;
  const { items = [], summary, total } = data ?? {};
  const assets = choices.data ?? [];
  const search = () => {
    if (page === 1 && applied === query.trim()) return void load();
    setApplied(query.trim()); setPage(1);
  };
  useEffect(() => {
    if (total !== undefined && page > 1 && (page - 1) * 10 >= total) setPage(Math.max(1, Math.ceil(total / 10)));
  }, [total, page, setPage]);

  const saveDisposition = async (payload: VulnerabilityDispositionUpdate) => {
    if (!disposing) return;
    setSubmitting(true);
    try {
      await updateVulnerabilityDisposition(disposing.id, payload);
      setDisposing(null); messageApi.success('处置状态已记录，漏洞证据保留'); await load();
    } catch (error) {
      messageApi.error(error instanceof Error ? error.message : '漏洞处置保存失败');
    } finally { setSubmitting(false); }
  };

  const columns: ColumnsType<VulnerabilityFinding> = [
    { title: '漏洞', key: 'identity', render: (_, item) => <div className="finding-identity"><span><FileWarning size={17} /></span><div><strong>{item.cve_id}</strong><small>{item.title}</small></div></div> },
    { title: '严重度', dataIndex: 'severity', width: 90, render: (value: VulnerabilitySeverity) => <Tag color={vulnerabilitySeverityColors[value]}>{vulnerabilitySeverityLabels[value]}</Tag> },
    { title: '资产 / 软件包', key: 'target', width: 190, render: (_, item) => <div className="stacked-cell"><strong>{item.asset_name}</strong><small>{item.package_name}</small></div> },
    { title: '版本证据', key: 'versions', width: 190, render: (_, item) => <div className="stacked-cell version-cell"><strong>{item.installed_version}</strong><small>修复于 {item.fixed_version}</small></div> },
    { title: '判定', dataIndex: 'conclusion', width: 120, render: (value: VulnerabilityConclusion) => <Tag color={value === 'confirmed' ? 'green' : 'gold'}>{value === 'confirmed' ? '已确认' : '需人工确认'}</Tag> },
    { title: '处置状态', dataIndex: 'disposition_status', width: 120, render: (value: VulnerabilityFinding['disposition_status']) => <Tag color={value === 'fixed' ? 'green' : value === 'open' ? 'red' : 'gold'}>{dispositionLabels[value]}</Tag> },
    { title: '操作', key: 'actions', width: 96, align: 'right', render: (_, item) => <div className="row-actions"><Tooltip title={item.disposition_status === 'fixed' ? '已由复扫验证修复' : '处置'}><Button type="text" disabled={item.disposition_status === 'fixed'} aria-label={'处置 ' + item.cve_id} icon={<ClipboardCheck size={17} />} onClick={() => setDisposing(item)} /></Tooltip><Tooltip title="查看证据"><Button type="text" aria-label={'查看 ' + item.cve_id} icon={<Eye size={17} />} onClick={() => setSelected(item)} /></Tooltip></div> },
  ];

  return <section className="vulnerabilities-page">{contextHolder}
    <div className="page-heading"><div><h1>漏洞治理</h1><p className="page-subtitle">按资产与严重度跟踪漏洞，记录处置结论与验证证据。</p></div></div>
    <ResourceFailure title="漏洞数据" {...list} retained={!!data} />
    {data && <ResourceFailure title="资产选项" {...choices} retained={!!choices.data} />}
    <div hidden={!data && !!list.error} className={`vulnerabilities-data-shell${loading ? ' is-loading' : ''}`}>
    {summary && <div className="metric-band finding-metrics">
      <div><span>当前漏洞</span><strong>{summary.critical + summary.high + summary.medium + summary.low}</strong></div>
      <div><span>严重 / 高危</span><strong>{summary.critical} / {summary.high}</strong></div>
      <div><span>已确认</span><strong>{summary.confirmed}</strong></div>
      <div><span>需人工确认</span><strong className="metric-text">{summary.manual_confirmation}</strong></div>
    </div>}
    <div className="finding-toolbar">
      <Input allowClear prefix={<Search size={16} />} placeholder="搜索 CVE、公告、资产或软件包" value={query} onChange={(event) => setQuery(event.target.value)} onPressEnter={search} />
      <Select aria-label="严重度筛选" value={severity} onChange={(value) => { setPage(1); setSeverity(value); }} options={[{ value: 'all', label: '全部严重度' }, ...Object.entries(vulnerabilitySeverityLabels).map(([value, label]) => ({ value, label }))]} />
      <Select aria-label="结论筛选" value={conclusion} onChange={(value) => { setPage(1); setConclusion(value); }} options={[{ value: 'all', label: '全部判定' }, { value: 'confirmed', label: '已确认' }, { value: 'manual_confirmation', label: '需人工确认' }]} />
      <Tooltip title="刷新"><Button aria-label="刷新" icon={<RefreshCw size={17} />} loading={loading} onClick={search} /></Tooltip>
    </div>
    <div className="finding-filter-row">
      <Select aria-label="资产筛选" showSearch optionFilterProp="label" value={assetId} onChange={(value) => { setPage(1); setAssetId(value); }} options={[{ value: 'all', label: '全部资产' }, ...assets.map((item) => ({ value: item.id, label: item.name + ' · ' + item.host }))]} />
      <Select aria-label="处置状态筛选" value={disposition} onChange={(value) => { setPage(1); setDisposition(value); }} options={Object.entries(dispositionLabels).map(([value, label]) => ({ value, label }))} />
    </div>
    <div className="finding-list-mobile">
      {items.map((item) => <button key={item.id} type="button" className="finding-mobile-item" onClick={() => setSelected(item)}>
        <span className="finding-mobile-top"><strong>{item.cve_id}</strong><Tag color={vulnerabilitySeverityColors[item.severity]}>{vulnerabilitySeverityLabels[item.severity]}</Tag></span>
        <span>{item.title}</span><small>{item.asset_name} · {item.package_name}</small>
        <span className="finding-mobile-bottom"><Tag color="gold">{dispositionLabels[item.disposition_status]}</Tag><small className="version-ellipsis" title={item.knowledge_version ?? undefined}>{item.knowledge_version ?? '未发布'}</small></span>
      </button>)}
      {!loading && items.length === 0 ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无匹配漏洞" /> : null}
      {loading && <Skeleton active />}
      {total !== undefined && total > 10 ? <Pagination current={page} pageSize={10} total={total} showSizeChanger={false} onChange={setPage} /> : null}
    </div>
    <div className="table-frame finding-table"><Table rowKey="id" columns={columns} dataSource={items} loading={loading} pagination={{ current: page, pageSize: 10, total, showSizeChanger: false, onChange: setPage }} scroll={{ x: 1040 }} locale={{ emptyText: data ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无匹配漏洞" /> : null }} /></div></div>
    <VulnerabilityDetailDrawer finding={items.find(item => item.id === selected?.id) ?? null} onClose={() => setSelected(null)} />
    <VulnerabilityDispositionModal finding={data ? disposing : null} submitting={submitting} onClose={() => setDisposing(null)} onSubmit={saveDisposition} />
  </section>;
}
