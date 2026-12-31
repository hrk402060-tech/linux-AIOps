import { useState } from 'react';
import { Alert, Button, Input, Modal, Select, Space, Table, Tag } from 'antd';
import { DatabaseBackup, FileCheck2, Search } from 'lucide-react';
import type { AuditLogEntry, AuditLogResponse } from '../api/audit-log';
import type { SettingsDataJob, SettingsJobPage } from '../api/settingsData';
import { usePageState } from '../hooks/useResource';
import { usePagedResource } from '../hooks/usePagedResource';
import { date, Failure, Panel } from './Panel';
import { read, request, useSubmit } from './request';

const labels: Record<string, string> = { login: '登录认证', user_access: '账号权限', cmdb: '业务目录' };
export function Audit() {
  const [search, update] = usePageState('audit:search', { operator: '', source: '', action: '' });
  const [query, apply] = usePageState('audit:query', '');
  const list = usePagedResource(['audit-log', query], (page, signal) =>
    read<AuditLogResponse>(`audit-log?page=${page}&page_size=20${query}`)(signal),
  { pageStateKey: 'audit:page', staleMs: 5_000, maxAgeMs: 30_000 });
  const submit = () => {
    const params = new URLSearchParams();
    Object.entries(search).forEach(([key, value]) => { if (value.trim()) params.set(key, value.trim()); });
    list.setPage(1);
    apply(params.size ? `&${params}` : '');
  };
  return <Panel title="审计日志" query={list}>
    <Space wrap className="filters">
      <Select aria-label="审计来源" allowClear value={search.source || undefined} placeholder="全部来源"
        options={Object.entries(labels).map(([value, label]) => ({ label, value }))}
        onChange={value => update({ ...search, source: value || '' })} />
      <Input aria-label="操作人" placeholder="操作人" value={search.operator} allowClear
        onChange={e => update({ ...search, operator: e.target.value })} onPressEnter={submit} />
      <Input aria-label="动作" placeholder="动作标识" value={search.action} allowClear
        onChange={e => update({ ...search, action: e.target.value })} onPressEnter={submit} />
      <Button icon={<Search size={16} />} onClick={submit}>查询</Button>
    </Space>
    {list.data && <Table<AuditLogEntry> rowKey="id" dataSource={list.data.items} scroll={{ x: 850 }}
      pagination={{ total: list.data.total, current: list.page, pageSize: 20, showSizeChanger: false, onChange: list.setPage }}
      columns={[{ title: '时间', dataIndex: 'occurred_at', render: date, width: 176 },
        { title: '来源', dataIndex: 'source', width: 108, render: (key: string) => labels[key] ?? key },
        { title: '操作人', dataIndex: 'operator' }, { title: '动作', dataIndex: 'action' },
        { title: '对象', dataIndex: 'target' }, { title: '详情', dataIndex: 'detail' }]} />}
  </Panel>;
}

const statuses = { queued: '排队中', running: '执行中', completed: '已完成', failed: '失败' };
const backup = 'system/data-jobs';
export function Backups() {
  const [selected, select] = useState<string>();
  const [poll, setPoll] = useState(true);
  const [sent, setSent] = useState(false);
  const jobs = usePagedResource(['system', 'backups'], (page, signal) =>
    read<SettingsJobPage>(`${backup}?category=backup&offset=${(page - 1) * 20}&limit=20`)(signal),
  { staleMs: 0, pollMs: poll ? 4_000 : 30_000, pageStateKey: 'jobs:page' });
  const busy = jobs.data?.items.some(job => ['queued', 'running'].includes(job.status));
  if (jobs.data && poll !== !!busy) setPoll(!!busy);
  const ready = !!jobs.data && !jobs.error && !busy && !jobs.refreshing;
  const canVerify = (item: SettingsDataJob) => item.kind === 'backup' && item.status === 'completed';
  return <Panel title="数据备份" query={jobs} tools={<Button type="primary" disabled={!ready}
    icon={<DatabaseBackup size={16} />} onClick={() => select('')}>创建备份</Button>}>
    {sent && <Alert type="success" showIcon message="任务已提交，请查看运行结果" closable onClose={() => setSent(false)} />}
    {jobs.data && <Table<SettingsDataJob> rowKey="id" dataSource={jobs.data.items} scroll={{ x: 780 }}
      locale={{ emptyText: '暂无备份记录' }}
      pagination={{ total: jobs.data.total, pageSize: 20, current: jobs.page, showSizeChanger: false, onChange: jobs.setPage }}
      columns={[
        { title: '任务', render: (_, item) => item.kind === 'backup' ? '创建备份' : '恢复验证' },
        { title: '状态', render: (_, item) => <Tag color={item.status === 'failed' ? 'red' : item.status === 'completed'
          ? 'green' : 'blue'}>{statuses[item.status]}</Tag> },
        { title: '创建时间', dataIndex: 'created_at', render: date }, { title: '结束时间', dataIndex: 'finished_at', render: date },
        { title: '结果', render: (_, item) => item.error_code || item.result?.filename ||
          (item.result?.verified ? '验证通过' : '—') },
        { title: '操作', render: (_, item) => canVerify(item) &&
          <Button icon={<FileCheck2 size={15} />} disabled={!ready} onClick={() => select(item.id)}>验证恢复</Button> },
      ]} />}
    {selected !== undefined && jobs.data && <BackupConfirm id={selected} close={() => select(undefined)}
      disabled={!ready || (!!selected && !jobs.data.items.some(job => job.id === selected && canVerify(job)))}
      done={() => { select(undefined); jobs.setPage(1); setSent(true); setPoll(true); }} />}
  </Panel>;
}

function BackupConfirm({ id, disabled, close, done }: { id: string; disabled: boolean; close: () => void; done: () => void }) {
  const [text, setText] = useState('');
  const action = useSubmit();
  const ready = text === 'yes' && !disabled;
  const submit = () => {
    if (!ready) return;
    const payload = id ? { kind: 'verify_backup', backup_job_id: id, confirmation: text } : { kind: 'backup', confirmation: text };
    void action.submit(signal => request(backup, 'POST', payload, signal), done);
  };
  return <Modal open title={id ? '验证备份恢复' : '创建数据备份'} okText="确认提交"
    okButtonProps={{ disabled: !ready }} onOk={submit} confirmLoading={action.pending}
    onCancel={() => { if (!action.pending) close(); }}>
    <Failure error={action.error} />
    <p>{id ? '验证将在隔离环境中执行。' : ''}请输入 yes 确认提交任务。</p>
    <Input aria-label="确认内容" value={text} onChange={e => setText(e.target.value)} disabled={action.pending} />
  </Modal>;
}
