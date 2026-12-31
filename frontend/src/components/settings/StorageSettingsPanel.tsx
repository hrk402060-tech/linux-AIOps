import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { Alert, Button, Descriptions, Input, Modal, Table, Tag } from 'antd';
import { Archive, ListFilter, RefreshCw, ShieldCheck, Trash2 } from 'lucide-react';
import { createSettingsDataJob, getCleanupPreview, getSettingsDataJobs, type CleanupPreview, type SettingsDataJob, type SettingsJobPage } from '../../api/settingsData';
import { formatPlatformDateTime } from '../../utils/platformPreferences';
import { useViewVisible } from '../../hooks/useResource';
import { usePagedResource } from '../../hooks/usePagedResource';
import { denyResource, resourceGeneration, updateResource } from '../../hooks/resourceStore';
import { ResourceFailure } from '../ResourceFailure';

const statuses = { queued: '排队中', running: '执行中', completed: '已完成', failed: '失败' };
const kinds = { cleanup: '历史清理', backup: '创建备份', verify_backup: '恢复验证' };
type Category = 'cleanup' | 'backup';
const pageSize = 8;
const isDenied = (cause: unknown) => cause instanceof Error && 'status' in cause &&
  [401, 403, 404, 410].includes(Number(cause.status));
const validPreview = (value: CleanupPreview) => !!value.confirmation_token && Date.parse(value.expires_at) > Date.now();

function useDataJobs(tab: Category) {
  const [polling, setPolling] = useState(false);
  const jobs = usePagedResource(['system', 'data-jobs', tab], (page, signal) =>
    getSettingsDataJobs(signal, tab, (page - 1) * pageSize, pageSize),
  { staleMs: 0, volatile: true, maxAgeMs: 60_000, pollMs: polling ? 4000 : 0, pageStateKey: `system:data-jobs:${tab}` });
  const { data, page, requestedPage, setPage } = jobs;
  const lastPage = data ? Math.max(1, Math.ceil(data.total / pageSize)) : page;
  useEffect(() => {
    setPolling(!!data?.items.some(item => item.status === 'queued' || item.status === 'running'));
  }, [data]);
  useEffect(() => {
    if (page === requestedPage && page > lastPage) setPage(lastPage);
  }, [lastPage, page, requestedPage, setPage]);
  return { ...jobs, ready: !!data && !jobs.error && !jobs.refreshing && page === requestedPage && page <= lastPage };
}

export function StorageSettingsPanel({ tab }: { tab: Category }) {
  return <DataJobsPanel key={tab} tab={tab} />;
}

function DataJobsPanel({ tab }: { tab: Category }) {
  const [preview, setPreview] = useState<CleanupPreview | null>(null);
  const jobs = useDataJobs(tab);
  const visible = useViewVisible();
  const [session] = useState(resourceGeneration);
  const denied = isDenied(jobs.error) || session !== resourceGeneration();
  const [working, setWorking] = useState(false);
  const [confirmation, setConfirmation] = useState('');
  const [verifyId, setVerifyId] = useState<string>();
  const [verifyText, setVerifyText] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const scopeGeneration = useRef(0);
  const mutation = useRef(false);
  const reading = useRef<AbortController>();
  const selected = jobs.data?.items.find(item => item.id === verifyId && item.kind === 'backup' && item.status === 'completed');
  const current = (scope: number) => session === resourceGeneration() && scope === scopeGeneration.current;
  const clear = () => {
    setConfirmation(''); setPreview(null);
    setVerifyId(undefined); setVerifyText('');
  };
  useLayoutEffect(() => {
    if (denied || !visible) {
      clear(); setNotice(''); setError(''); setWorking(false); mutation.current = false;
    }
    return () => { scopeGeneration.current += 1; reading.current?.abort(); };
  }, [denied, visible]);
  useLayoutEffect(() => {
    if (verifyId && !selected) { setVerifyId(undefined); setVerifyText(''); }
    if (!jobs.error) return;
    reading.current?.abort();
    setVerifyText('');
    setConfirmation(value => value === 'yes' || value === 'delete' ? '' : value);
    setPreview(null);
  }, [selected, verifyId, jobs.error]);
  useEffect(() => {
    if (!preview) return;
    const timer = window.setTimeout(() => {
      clear(); setError('清理预览已过期，请重新统计清理范围');
    }, Math.max(0, Date.parse(preview.expires_at) - Date.now()));
    return () => window.clearTimeout(timer);
  }, [preview]);
  const failure = (cause: unknown, fallback: string) => {
    if (cause instanceof Error && isDenied(cause)) { denyResource('system', cause); return; }
    setError(cause instanceof Error ? cause.message : fallback);
  };
  const inspect = async () => {
    if (mutation.current || denied || !visible || jobs.error) return;
    const scope = scopeGeneration.current;
    const controller = new AbortController();
    reading.current = controller;
    mutation.current = true; setWorking(true); setError(''); setNotice(''); clear();
    try {
      const result = await getCleanupPreview(controller.signal);
      if (!current(scope) || controller.signal.aborted) return;
      if (!validPreview(result)) { setError('清理预览已失效，请重新统计清理范围'); return; }
      setPreview(result);
    } catch (cause) {
      if (current(scope) && !controller.signal.aborted) failure(cause, '清理范围统计失败');
    } finally {
      if (current(scope)) { mutation.current = false; reading.current = undefined; setWorking(false); }
    }
  };
  const enqueue = async (kind: SettingsDataJob['kind']) => {
    if (mutation.current || !jobs.ready || denied || !visible || session !== resourceGeneration()) return;
    if (kind === 'cleanup' && (!preview || !validPreview(preview) || !preview.total || confirmation !== 'delete')) return;
    if (kind === 'backup' && confirmation !== 'yes') return;
    if (kind === 'verify_backup' && (!selected || verifyText !== 'yes')) return;
    const scope = scopeGeneration.current;
    mutation.current = true; setWorking(true); setError(''); setNotice('');
    try {
      const job = await createSettingsDataJob({
        kind, confirmation: kind === 'verify_backup' ? verifyText : confirmation,
        ...(kind === 'verify_backup' ? { backup_job_id: selected?.id } : {}),
        ...(kind === 'cleanup' && preview ? { preview } : {}),
      });
      if (!current(scope)) return;
      updateResource<SettingsJobPage>(['system', 'data-jobs', tab, 1], page => page.items.some(item => item.id === job.id)
        ? page : { items: [job, ...page.items].slice(0, pageSize), total: page.total + 1 });
      if (jobs.page !== 1) jobs.setPage(1);
      clear(); setNotice(`${kinds[kind]}已提交后台执行`);
    } catch (cause) {
      if (current(scope)) { clear(); failure(cause, '数据任务提交失败，请刷新后核对'); }
    } finally { if (current(scope)) { mutation.current = false; setWorking(false); } }
  };
  if (denied || !visible) return <ResourceFailure title="数据任务" {...jobs} retained={false} />;
  return <section className="settings-section" aria-label="数据后台任务">
    <h3>{tab === 'cleanup' ? '清理预览与执行' : '备份任务与恢复验证'}</h3>
    {error ? <Alert type="error" showIcon message={error} /> : null}
    {notice ? <Alert type="success" showIcon message={notice} /> : null}
    {tab === 'cleanup' ? <>
      <Button icon={<ListFilter size={16} />} disabled={working || !!jobs.error} onClick={() => void inspect()}>统计清理范围</Button>
      {preview ? <Descriptions className="settings-result" column={1} size="small" items={[
        { key: 'retention', label: '保留期限', children: `${preview.retention_days} 天` },
        { key: 'cutoff', label: '截止时间', children: formatPlatformDateTime(preview.cutoff_at) },
        { key: 'expires', label: '预览有效至', children: formatPlatformDateTime(preview.expires_at) },
        ...preview.counts.map((entry) => ({ key: entry.resource, label: entry.label, children: `${entry.count} 条` })),
        { key: 'total', label: '合计', children: `${preview.total} 条` },
      ]} /> : null}
    </> : null}
    {tab === 'backup' ? <Alert showIcon type="info" message="此处验证加密备份能否恢复到隔离 SQLite。PostgreSQL 原生归档需另做恢复演练。" /> : null}
    <div className="settings-job-actions">
      <Input aria-label={tab === 'cleanup' ? '输入 delete 确认清理' : '输入 yes 确认备份操作'}
        placeholder={tab === 'cleanup' ? 'delete' : 'yes'} value={confirmation} disabled={working || (tab === 'cleanup' && !preview)}
        autoComplete="off" onChange={(event) => setConfirmation(event.target.value)} />
      {tab === 'cleanup' ? <Button danger icon={<Trash2 size={16} />} loading={working}
        disabled={!jobs.ready || !preview || !validPreview(preview) || !preview.total || confirmation !== 'delete'}
        onClick={() => void enqueue('cleanup')}>执行清理</Button>
        : <Button icon={<Archive size={16} />} loading={working} disabled={!jobs.ready || confirmation !== 'yes'}
          onClick={() => void enqueue('backup')}>创建备份</Button>}
      <Button aria-label="刷新数据任务" icon={<RefreshCw size={16} />} loading={jobs.loading || jobs.refreshing} disabled={working} onClick={() => void jobs.refresh()} />
    </div>
    <ResourceFailure title="数据任务" {...jobs} retained={!!jobs.data} />
    <Table<SettingsDataJob> rowKey="id" loading={jobs.loading} dataSource={jobs.data?.items} size="small" scroll={{ x: 700 }}
      locale={{ emptyText: jobs.data ? '暂无数据任务' : null }}
      pagination={jobs.data ? {
        pageSize, total: jobs.data.total, current: jobs.page, disabled: working,
        showSizeChanger: false, showTotal: total => `共 ${total} 条`,
        onChange: page => { clear(); setNotice(''); setError(''); jobs.setPage(page); },
      } : false} columns={[
        { title: '任务', dataIndex: 'kind', render: (value: SettingsDataJob['kind']) => kinds[value] },
        { title: '状态', dataIndex: 'status', render: (value: SettingsDataJob['status']) =>
          <Tag color={value === 'completed' ? 'success' : value === 'failed' ? 'error' : 'default'}>{statuses[value]}</Tag> },
        { title: '创建时间', dataIndex: 'created_at', render: (value: string) => formatPlatformDateTime(value) },
        { title: '结果', render: (_, item) => item.error_code ?? (item.kind === 'cleanup'
          ? item.result.total === undefined ? '—' : `${item.result.total} 条`
          : item.result.verified ? '隔离恢复验证通过' : '待验证') },
        { title: '操作', render: (_, item) => item.kind === 'backup' && item.status === 'completed'
          ? <Button icon={<ShieldCheck size={15} />} disabled={working || !jobs.ready}
            onClick={() => { clear(); setVerifyId(item.id); }}>重新验证</Button> : null },
      ]} expandable={{ expandedRowRender: (item) => <div className="settings-job-result">
        <span>任务 ID：<code>{item.id}</code></span>
        {item.result.filename ? <span>文件：<code>{item.result.filename}</code></span> : null}
        {item.result.sha256 ? <span>SHA-256：<code>{item.result.sha256}</code></span> : null}
        {item.result.table_count !== undefined ? <span>表：{item.result.table_count}，记录：{item.result.row_count}，大小：{item.result.bytes} 字节</span> : null}
        {item.result.requires_original_master_key ? <span>恢复需要原凭据主密钥，密钥不包含在备份中。</span> : null}
    </div> }} />
    <Modal open={!!selected} title="重新验证备份" okText="确认重新验证" cancelText="取消"
      confirmLoading={working} okButtonProps={{ disabled: working || !jobs.ready || verifyText !== 'yes' }}
      onCancel={() => { if (!working) clear(); }} onOk={() => void enqueue('verify_backup')}>
      <p>备份任务：<code>{selected?.id}</code></p>
      {selected?.result.filename && <p>备份文件：<code>{selected.result.filename}</code></p>}
      <Input aria-label="输入 yes 确认重新验证" placeholder="yes" value={verifyText} disabled={working}
        autoComplete="off" onChange={event => setVerifyText(event.target.value)} />
    </Modal>
  </section>;
}
