import { useCallback, useEffect, useMemo, useState } from 'react';
import { Alert, Button, Dropdown, Empty, Input, Pagination, Progress, Segmented, Skeleton, Switch, Tooltip } from 'antd';
import { usePageState } from '../hooks/useResource';
import { LastSuccessfulRead } from '../components/ResourceFailure';
import { ArrowRight, CalendarCheck, ChevronRight, Clock3, ListChecks, LoaderCircle, PanelRightClose, Plus, RadioTower, RefreshCw, Search } from 'lucide-react';
import type { PageKey } from '../App';
import type { AuthUser } from '../api/auth';
import { canAccessPage } from '../utils/pageAccess';
import { AutomationRecords } from './AutomationRecords';
import { AutomationWorkflows } from './AutomationWorkflows';
import { ExecutionNodes } from './ExecutionNodes';
import {
  buildWorkbenchTasks, filterWorkbenchTasks, formatWorkbenchTime, useWorkbenchData,
  moduleEntries, statusLabels, statusTone, type WorkbenchTask,
} from './automation-workbench';
import './automation-workbench.css';

function TaskDetail({ task, open, onClose, onNavigate }: {
  task: WorkbenchTask | undefined; open: boolean; onClose: () => void; onNavigate: (page: PageKey) => void;
}) {
  return <div className="automation-detail-track">
    <section className="automation-detail" role="region" aria-label="任务详情" aria-hidden={!open}>
      {task ? <>
        <header>
          <span className="automation-detail-symbol"><ListChecks size={21} /></span>
          <div><span className="automation-module-label">{task.module}</span><h2>{task.name}</h2></div>
          <Tooltip title="收起详情"><Button type="text" aria-label="收起详情" tabIndex={open ? 0 : -1}
            icon={<PanelRightClose size={18} />} onClick={onClose} /></Tooltip>
        </header>
        <span className={`automation-state ${statusTone(task.status)}`}>{statusLabels[task.status] ?? task.status}</span>
        <dl className="automation-facts">
          <div><dt>任务编号</dt><dd>{task.id}</dd></div>
          <div><dt>任务类型</dt><dd>{task.recordTab === 'approvals' ? '审批申请' : task.recordTab === 'changes' ? '变更记录'
            : task.category === 'change' ? '补丁建议' : task.module === '定时扫描' ? '定时计划' : '检查任务'}</dd></div>
          {task.facts.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value || '—'}</dd></div>)}
          <div><dt>更新时间</dt><dd>{formatWorkbenchTime(task.updatedAt)}</dd></div>
        </dl>
        {task.progress !== null ? <div className="automation-progress"><span>执行进度</span><Progress percent={task.progress}
          status={task.status === 'failed' ? 'exception' : task.status === 'completed' ? 'success' : 'normal'} strokeColor="#258477" /></div> : null}
        {task.error ? <Alert type="error" showIcon message={task.error} /> : null}
        {task.logs.length ? <section className="automation-execution-log" aria-label="执行记录"><h3>执行记录</h3>
          <ol>{task.logs.map((log, index) => <li key={`${log.occurred_at}:${index}`}>
            <time>{formatWorkbenchTime(log.occurred_at)}</time><span>{log.message}</span>
          </li>)}</ol>
        </section> : null}
        <footer><Button type="primary" disabled={!open} icon={<ArrowRight size={15} />} onClick={() => onNavigate(task.page)}>
          {task.recordTab === 'approvals' ? '查看审批记录' : task.recordTab === 'changes' ? '查看变更记录'
            : task.category === 'change' ? '查看补丁建议' : '查看执行记录'}
        </Button></footer>
      </> : null}
    </section>
  </div>;
}

export function AutomationPage({ onNavigate, currentUser }: { onNavigate: (page: PageKey) => void; currentUser?: AuthUser }) {
  const [search, setSearch] = usePageState('automation:search', '');
  const [category, setCategory] = usePageState('automation:category', 'all');
  const [pendingOnly, setPendingOnly] = usePageState('automation:pending', false);
  const [page, setPage] = usePageState('automation:page', 1);
  const [selectedKey, setSelectedKey] = useState<string | null>(null);
  const [detailOpen, setDetailOpen] = useState(false);
  const [recordTab, setRecordTab] = usePageState('automation:records', 'approvals');
  const workflowScope = currentUser?.role === 'admin' && currentUser.enabled && !currentUser.must_change_password
    ? JSON.stringify([currentUser.id, currentUser.access_revision, currentUser.asset_scope, currentUser.permissions]) : null;
  const allowed = useCallback((page: PageKey, action: 'read' | 'write' = 'read') => !currentUser || canAccessPage(currentUser, page, action), [currentUser]);
  const visibleModules = moduleEntries.filter(({ key }) => allowed(key));
  const writableModules = visibleModules.filter(({ key }) => allowed(key, 'write'));
  const showIntegrations = allowed('alerts');
  const { data, errors, load, loading, pending } = useWorkbenchData(allowed);
  const tasks = useMemo(() => buildWorkbenchTasks(data), [data]);
  const filtered = useMemo(() => filterWorkbenchTasks(tasks, search, category, pendingOnly), [tasks, search, category, pendingOnly]);
  const selected = tasks.find((task) => task.key === selectedKey);
  const resetPage = () => { setPage(1); setDetailOpen(false); };
  const pageSize = 8;
  const currentPage = Math.min(page, Math.max(1, Math.ceil(filtered.length / pageSize)));
  const pageRows = filtered.slice((currentPage - 1) * pageSize, currentPage * pageSize);
  const selectionVisible = pageRows.some((task) => task.key === selectedKey);
  const showDetail = detailOpen && !!selected && selectionVisible;
  useEffect(() => {
    if (!selectionVisible) {
      setDetailOpen(false);
      if (document.activeElement?.closest('.automation-detail')) document.getElementById('automation-queue-title')?.focus();
    }
  }, [selectionVisible]);
  const closeDetail = () => {
    setDetailOpen(false);
    document.getElementById(`automation-row-${selectedKey}`)?.focus();
  };
  const metrics = [
    { key: 'schedules', label: '启用计划', count: data?.schedules?.filter((item) => item.enabled).length, icon: CalendarCheck },
    { key: 'running', label: '执行中检查', count: data && data.baselines && data.exposures && data.risks
      ? tasks.filter((item) => ['scanning', 'assessing', 'aggregating'].includes(item.status)).length : null, icon: LoaderCircle },
    { key: 'pending', label: '待确认补丁', count: data?.patches?.filter((item) => ['pending_approval', 'manual_confirmation'].includes(item.status)).length, icon: Clock3 },
    { key: 'integrations', label: '启用告警来源', count: data?.integrations?.filter((item) => item.status === 'active').length, icon: RadioTower },
  ];

  return <section className="automation-page automation-workbench">
    <div className="page-heading">
      <div><h1>自动化任务</h1><p className="page-subtitle">统一查看定时扫描、基线、暴露面、弱口令与补丁建议的待办。</p></div>
      <div className="automation-heading-actions">
        <Button aria-label="刷新自动化任务" icon={<RefreshCw size={16} />} onClick={load}>刷新</Button>
        {workflowScope && <AutomationWorkflows key={workflowScope} scope={workflowScope} />}
        {workflowScope && <ExecutionNodes key={`nodes:${workflowScope}`} scope={workflowScope} />}
        {writableModules.length ? <Dropdown trigger={['click']} menu={{ items: writableModules.map((entry) => ({
          key: entry.key, label: entry.label, onClick: () => onNavigate(entry.key),
        })) }}>
          <Button type="primary" icon={<Plus size={16} />}>新建任务</Button>
        </Dropdown> : null}
      </div>
    </div>
    {errors.length ? <Alert role="alert" type="warning" showIcon
      message={`部分数据加载失败：${errors.map(item => item.source).join('、')}`}
      description={errors.map(({ source, updatedAt }) => updatedAt === null
        ? <div key={source}>{source}：暂无可用数据</div>
        : <div key={source}>已保留上次数据<LastSuccessfulRead source={source} updatedAt={updatedAt} /></div>)}
      action={<Button size="small" onClick={load}>重试</Button>} /> : null}
    <div className="automation-metrics">
      {metrics.filter(({ key }) => showIntegrations || key !== 'integrations').map(({ key, label, count, icon: Icon }) => <div key={key} data-testid={`automation-metric-${key}`}>
        <div><span>{label}</span><strong>{count ?? '—'}</strong></div><Icon size={22} aria-hidden="true" />
      </div>)}
    </div>
    {visibleModules.length ? <nav className="automation-module-shortcuts" aria-label="任务模块入口">
      {visibleModules.map((entry) => <Button type="text" key={entry.key} aria-label={`进入${entry.label}`} onClick={() => onNavigate(entry.key)}>
        {entry.label}<span>{data?.[entry.dataKey]?.length ?? '—'}</span><ChevronRight size={13} />
      </Button>)}
    </nav> : null}
    <div className="automation-controls">
      <Input aria-label="搜索任务" allowClear prefix={<Search size={16} />} placeholder="搜索任务名称、目标或执行记录"
        value={search} onChange={(event) => { setSearch(event.target.value); resetPage(); }} />
      <Segmented aria-label="任务类型" value={category} onChange={(value) => { setCategory(String(value)); resetPage(); }}
        options={[{ label: '全部', value: 'all' }, { label: '检查', value: 'check' }, { label: '变更', value: 'change' }]} />
      <label className="automation-pending"><Switch size="small" aria-label="仅看待确认" checked={pendingOnly} onChange={value => { setPendingOnly(value); resetPage(); }} />仅看待确认</label>
    </div>
    <div>
      <div className={`automation-console${showDetail ? ' is-detail-open' : ''}`} data-testid="automation-console">
        <section className="automation-queue" aria-label="任务队列">
          <header><h2 id="automation-queue-title" tabIndex={-1}>任务队列</h2>
            <span>{!filtered.length && loading ? '加载中…' : !filtered.length && errors.length ? '部分来源不可用' : `${filtered.length} 项已加载记录`}</span></header>
          {!filtered.length && loading ? <div className="automation-queue-skeleton"><Skeleton active paragraph={{ rows: 5 }} /></div>
            : filtered.length ? <div className="automation-queue-list">
              {pageRows.map((task, index) => <button type="button"
                className="automation-queue-row" id={`automation-row-${task.key}`} key={task.key}
                aria-label={`查看任务：${task.name}`} aria-pressed={showDetail && selectedKey === task.key}
                onClick={() => { setSelectedKey(task.key); setDetailOpen(true); }}>
                <span className="automation-row-index">{String((currentPage - 1) * pageSize + index + 1).padStart(2, '0')}</span>
                <span className="automation-row-name"><strong>{task.name}</strong><small>{task.module} · {task.target}</small></span>
                <span className="automation-row-meta"><span className={`automation-state ${statusTone(task.status)}`}>{statusLabels[task.status] ?? task.status}</span>
                  <time>{formatWorkbenchTime(task.updatedAt)}</time></span>
                <ChevronRight size={15} aria-hidden="true" />
              </button>)}
            </div> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={search || category !== 'all' || pendingOnly ? '没有符合条件的任务' : writableModules.length ? '暂无任务，可新建任务或进入模块创建' : '暂无任务'} />}
          <Pagination size="small" hideOnSinglePage showSizeChanger={false} pageSize={pageSize} current={currentPage}
            total={filtered.length} onChange={(next) => { setPage(next); setDetailOpen(false); }} />
        </section>
        <TaskDetail task={selected} open={showDetail} onClose={closeDetail} onNavigate={(target) => {
          if (selected?.recordTab) {
            setRecordTab(selected.recordTab);
            document.getElementById('automation-records')?.scrollIntoView?.({ behavior: 'smooth', block: 'start' });
          } else onNavigate(target);
        }} />
      </div>
      <AutomationRecords data={data} pending={pending} activeTab={!showIntegrations && recordTab === 'integrations' ? 'approvals' : recordTab}
        onTabChange={setRecordTab} showIntegrations={showIntegrations} />
    </div>
  </section>;
}
