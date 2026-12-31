import { useEffect, useMemo, useRef, useState } from 'react';
import { Alert, Button, Input, message, Select, Skeleton, Tabs, Tooltip } from 'antd';
import { FileUp, Play, RefreshCw, Search } from 'lucide-react';

import {
  cancelKnowledgeBackfill, createKnowledgeBackfill, getKnowledgeAdvisories, getKnowledgeBackfills,
  getKnowledgeCoverage, getKnowledgeReleases, getKnowledgeSources, getKnowledgeSummary,
  getKnowledgeSyncRuns, importKnowledgePackage, resumeKnowledgeBackfill, rollbackKnowledgeRelease,
  syncKnowledgeSource,
} from '../api/knowledge';
import { KnowledgeImportDrawer } from '../components/KnowledgeImportDrawer';
import { ApiError } from '../api/client';
import { invalidateResource, resourceGeneration } from '../hooks/resourceStore';
import { LastSuccessfulRead } from '../components/ResourceFailure';
import type { KnowledgeBackfill, KnowledgeImportPayload, KnowledgeRelease, KnowledgeSource, KnowledgeSyncRun } from '../types/knowledge';
import { usePageState, useResource } from '../hooks/useResource';
import { AdvisoryTable, BackfillTable, CoverageTable, ReleaseTable, SourceTable, SyncRunTable } from '../components/KnowledgeTables';

const statusPollMs = 30_000;

function useRunUpdates(records: KnowledgeSyncRun[] | undefined) {
  const previous = useRef<KnowledgeSyncRun[] | undefined>(undefined);
  useEffect(() => {
    const before = previous.current;
    previous.current = records;
    if (!before || !records || before === records) return;
    const prior = new Map(before.map(item => [item.id, item]));
    const changed = records.some(item => {
      if (item.status !== 'completed' && item.status !== 'failed') return false;
      const old = prior.get(item.id);
      return old?.status !== item.status || old.finished_at !== item.finished_at;
    });
    // A previous summary request may predate the observed completion.
    if (changed) {
      for (const view of ['coverage', 'summary', 'sources']) invalidateResource(['knowledge', view]);
    }
  }, [records]);
}

function useKnowledgeData(tab: string) {
  const summary = useResource(['knowledge', 'summary'], getKnowledgeSummary);
  const coverage = useResource(['knowledge', 'coverage'], getKnowledgeCoverage,
    { pollMs: data => tab === 'coverage' && data ? statusPollMs : 0 });
  const advisories = useResource(['knowledge', 'advisories'], getKnowledgeAdvisories,
    { enabled: tab === 'advisories', maxAgeMs: 60_000 });
  const sources = useResource(['knowledge', 'sources'], getKnowledgeSources, { enabled: tab === 'sources' });
  const releases = useResource(['knowledge', 'releases'], getKnowledgeReleases, { enabled: tab === 'releases' });
  const runs = useResource(['knowledge', 'sync-runs'], getKnowledgeSyncRuns,
    { enabled: tab === 'runs', volatile: true,
      pollMs: data => !data ? 0 : data.some(item => item.status === 'running') ? 5000 : statusPollMs });
  useRunUpdates(runs.data);
  const backfills = useResource(['knowledge', 'backfills'], getKnowledgeBackfills,
    { enabled: tab === 'backfills', volatile: true,
      pollMs: data => data?.some(item => ['queued', 'running'].includes(item.status)) ? 3000 : 0 });
  const active = backfills.data?.some(item => ['queued', 'running'].includes(item.status));
  const resources = [summary, coverage, advisories, sources, releases, runs, backfills];
  const labels = ['知识库概况', '覆盖情况', '公告库', '数据源', '发布版本', '同步记录', '历史回填'];
  const errors = [...new Set(resources.flatMap(item => item.error ? [item.error.message] : []))];
  const retained = resources.flatMap((item, index) => item.error && item.data !== undefined
    ? [{ source: labels[index], updatedAt: item.updatedAt }] : []);
  const refresh = () => resources.forEach(item => { void item.refresh(); });
  return { summary: summary.data, coverage: coverage.data, advisories: advisories.data,
    sources: sources.data, releases: releases.data, runs: runs.data, backfills: backfills.data,
    errors, retained, refresh, active, loading: resources.some(item => item.loading) };
}

export function KnowledgePage() {
  const [tab, setTab] = usePageState('knowledge:tab', 'coverage');
  const { summary, coverage, advisories, sources, releases, runs, backfills,
    active, refresh, errors, retained, loading } = useKnowledgeData(tab);
  const [submitting, setSubmitting] = useState(false);
  const inFlight = useRef(new Set<string>());
  const [syncing, setSyncing] = useState<ReadonlySet<string>>(() => new Set());
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [query, setQuery] = usePageState('knowledge:query', '');
  const [severity, setSeverity] = usePageState('knowledge:severity', 'all');
  const [osFamily, setOsFamily] = usePageState('knowledge:os', 'all');
  const [messageApi, contextHolder] = message.useMessage();

  const filtered = useMemo(() => advisories?.filter((item) => {
    const keyword = query.trim().toLowerCase();
    const content = `${item.cve_id} ${item.advisory_id} ${item.title} ${item.source_name}`.toLowerCase();
    return (!keyword || content.includes(keyword)) && (severity === 'all' || item.severity === severity)
      && (osFamily === 'all' || item.os_family === osFamily);
  }), [advisories, osFamily, query, severity]);

  const importPackage = async (payload: KnowledgeImportPayload) => {
    setSubmitting(true);
    try { await importKnowledgePackage(payload); messageApi.success('签名校验通过，知识版本已激活'); }
    catch (error) { messageApi.error(error instanceof Error ? error.message : '导入失败'); throw error; }
    finally { setSubmitting(false); }
  };

  const rollback = async (release: KnowledgeRelease) => {
    try { await rollbackKnowledgeRelease(release.id); messageApi.success(`已回滚至 ${release.version}`); }
    catch (error) { messageApi.error(error instanceof Error ? error.message : '回滚失败'); }
  };

  const sync = async (source: KnowledgeSource) => {
    if (inFlight.current.has(source.id)) return;
    const scope = resourceGeneration();
    inFlight.current.add(source.id);
    setSyncing(new Set(inFlight.current));
    try {
      const run = await syncKnowledgeSource(source.id);
      if (scope !== resourceGeneration()) return;
      if (run.status === 'completed') messageApi.success(run.message || '同步完成');
      else if (run.status === 'failed') messageApi.error(run.message || '同步失败');
      else messageApi.info('同步进行中');
    } catch (error) {
      if (scope !== resourceGeneration()) return;
      if (error instanceof ApiError && error.status < 500 && error.status !== 408) messageApi.error(error.message);
      else messageApi.warning('同步结果待确认，请查看同步记录');
    } finally {
      inFlight.current.delete(source.id);
      setSyncing(new Set(inFlight.current));
    }
  };

  const startBackfill = async () => {
    try { await createKnowledgeBackfill({ batch_size: 10, delay_seconds: 2 }); messageApi.success('历史回填已启动'); }
    catch (error) { messageApi.error(error instanceof Error ? error.message : '启动失败'); }
  };

  const resumeBackfill = async (item: KnowledgeBackfill) => {
    try { await resumeKnowledgeBackfill(item.id); messageApi.success('历史回填已续跑'); }
    catch (error) { messageApi.error(error instanceof Error ? error.message : '续跑失败'); }
  };

  const cancelBackfill = async (item: KnowledgeBackfill) => {
    try { await cancelKnowledgeBackfill(item.id); messageApi.success('历史回填已取消'); }
    catch (error) { messageApi.error(error instanceof Error ? error.message : '取消失败'); }
  };

  const pending = loading ? <Skeleton active paragraph={{ rows: 4 }} /> : null;
  const tabs = [
    { key: 'coverage', label: '覆盖状态', children: coverage ? <>
      <div className="knowledge-policy"><span>发布流程：暂存校验后发布</span><span>同步失败：保留上一生产版本并告警</span>
        <span>严重情报：每 {coverage.critical_check_interval_hours} 小时增量检查</span></div>
      <CoverageTable items={coverage.sources} loading={false} /></> : pending },
    { key: 'advisories', label: '公告库', children: <>
      <div className="knowledge-toolbar"><Input allowClear prefix={<Search size={16} />} placeholder="搜索 CVE、公告号、标题或来源" value={query} onChange={(event) => setQuery(event.target.value)} /><Select value={severity} onChange={setSeverity} options={[{ value: 'all', label: '全部等级' }, { value: 'critical', label: '严重' }, { value: 'high', label: '高危' }, { value: 'medium', label: '中危' }, { value: 'low', label: '低危' }]} /><Select value={osFamily} onChange={setOsFamily} options={[{ value: 'all', label: '全部系统' }, ...Array.from(new Set((advisories ?? []).map((item) => item.os_family))).map((value) => ({ value, label: value }))]} /></div>
      {filtered ? <AdvisoryTable items={filtered} loading={false} /> : pending}</> },
    { key: 'sources', label: '数据源', children: sources ? <SourceTable items={sources} loading={false} syncing={syncing} onSync={sync} /> : pending },
    { key: 'releases', label: '发布版本', children: releases ? <ReleaseTable items={releases} loading={false} onRollback={rollback} /> : pending },
    { key: 'runs', label: '同步记录', children: runs ? <SyncRunTable items={runs} loading={false} /> : pending },
    { key: 'backfills', label: '历史回填', children: backfills ? <>
      <div className="backfill-toolbar"><div><strong>openEuler 历史公告</strong><span>逐页暂存、校验和发布，失败后从当前页续跑。</span></div>
        <Button type="primary" icon={<Play size={16} />} disabled={active} onClick={() => void startBackfill()}>启动历史回填</Button></div>
      <BackfillTable items={backfills} loading={false} onResume={resumeBackfill} onCancel={cancelBackfill} /></> : pending },
  ];

  return <section className="knowledge-page">{contextHolder}
    <div className="page-heading"><div><h1>漏洞知识库</h1><p className="page-subtitle">管理官方安全公告、数据源同步与知识版本发布。</p></div><div>
      <Tooltip title="刷新"><Button aria-label="刷新" icon={<RefreshCw size={17} />} onClick={refresh} /></Tooltip>
      <Button type="primary" icon={<FileUp size={17} />} onClick={() => setDrawerOpen(true)}>导入签名包</Button></div></div>
    {errors.length > 0 && <Alert type="warning" showIcon message={errors.join('、')}
      description={retained.length ? retained.map(item => <LastSuccessfulRead key={item.source} {...item} />) : null}
      action={<Button size="small" onClick={refresh}>重试</Button>} />}
    {coverage && !coverage.is_complete && <Alert className="knowledge-coverage-alert" type="warning" showIcon
      message="知识库覆盖不完整" description={coverage.completeness_note} />}
    <div className="metric-band">
      <div><span>当前版本</span><strong className="metric-text metric-version" title={summary?.active_version ?? undefined}>{summary ? summary.active_version ?? '未发布' : '—'}</strong></div>
      <div><span>有效公告</span><strong>{summary?.advisory_count ?? '—'}</strong></div>
      <div><span>数据源</span><strong>{summary?.source_count ?? '—'}</strong></div>
      <div><span>国产来源</span><strong>{summary?.domestic_source_count ?? '—'}</strong></div>
    </div>
    <Tabs activeKey={tab} onChange={setTab} items={tabs} />
    <KnowledgeImportDrawer open={drawerOpen} submitting={submitting} onClose={() => setDrawerOpen(false)} onSubmit={importPackage} />
  </section>;
}
