import { formatPlatformDateTime } from '../../utils/platformPreferences';
import { useEffect, useRef, useState } from 'react';
import { Button, Descriptions, Empty, List, Modal, Skeleton, Space, Table, Typography } from 'antd';
import { Eye, X } from 'lucide-react';
import type { AuthUser } from '../../api/auth';
import {
  getAlertAnalyses, getDiagnosticJobs,
  type DiagnosticJob, type ExternalAlert,
} from '../../api/externalAlerts';
import { usePagedResource } from '../../hooks/usePagedResource';
import { useResource } from '../../hooks/useResource';
import { ResourceFailure } from '../ResourceFailure';
import { canAccessPage } from '../../utils/pageAccess';
import { DiagnosticJobTag, isActiveDiagnosticJob } from './DiagnosticJobTag';

interface HistoryProps {
  alert: ExternalAlert; currentUser: Pick<AuthUser, 'role' | 'permissions'>; onCancel: (job: DiagnosticJob) => void;
}

export function DiagnosticJobHistoryPanel(props: HistoryProps) {
  const { alert, currentUser } = props;
  return <History key={JSON.stringify([alert.id, alert.received_at, currentUser.role, currentUser.permissions])} {...props} />;
}

function History({ alert, currentUser, onCancel }: HistoryProps) {
  const scope = ['alerts', 'diagnostic-jobs', alert.id, alert.received_at, currentUser.role, currentUser.permissions];
  const history = usePagedResource(scope, async (page, signal) => {
    const result = await getDiagnosticJobs(alert.id, (page - 1) * 10, 10, signal);
    if (result.items.some(job => job.alert_id !== alert.id)) throw new Error('诊断任务与当前告警不匹配');
    return result;
  });
  const latestJob = alert.latest_job?.alert_id === alert.id ? alert.latest_job : undefined;
  const version = latestJob?.updated_at;
  const seen = useRef(version);
  useEffect(() => {
    if (seen.current === version) return;
    seen.current = version;
    void history.refresh();
  }, [version, history.refresh]);
  const [selected, setSelected] = useState<string>();
  const rows = history.data?.items.map(job => latestJob && latestJob.id === job.id ? latestJob : job);
  const attemptTarget = rows?.find(job => job.id === selected);
  const attempts = useResource([...scope, 'attempts', selected], async signal => {
    const result = await getAlertAnalyses(alert.id, 0, 3, selected, signal);
    if (result.some(item => (item.alert_id != null && item.alert_id !== alert.id) || item.job_id !== selected)) {
      throw new Error('尝试证据与当前诊断任务不匹配');
    }
    return result;
  }, { enabled: !!attemptTarget, volatile: true, maxAgeMs: 60_000 });
  useEffect(() => { if (!attemptTarget) setSelected(undefined); }, [attemptTarget]);
  return <section><Typography.Title level={5}>诊断任务</Typography.Title>
    <ResourceFailure title="诊断任务" {...history} retained={!!history.data} />
    <Table<DiagnosticJob> rowKey="id" size="small" dataSource={rows}
      locale={{ emptyText: history.loading ? <Skeleton active /> : history.data ? <Empty description="暂无诊断任务" /> : null }} scroll={{ x: 620 }}
      pagination={history.data ? { current: history.page, pageSize: 10, total: history.data.total, showSizeChanger: false, onChange: history.setPage } : false}
      columns={[
        { title: '状态', width: 130, render: (_, job) => <DiagnosticJobTag job={job} /> },
        { title: '尝试', width: 75, render: (_, job) => `${job.attempt_count} / ${job.max_attempts}` },
        { title: '下次重试', width: 160, render: (_, job) => job.next_attempt_at ? formatPlatformDateTime(job.next_attempt_at) : '-' },
        { title: '最近错误', width: 150, render: (_, job) => job.last_error_code ?? '-' },
        { title: '操作', width: 90, render: (_, job) => <Space size={4}>
          <Button aria-label={`查看尝试 ${job.id}`} icon={<Eye size={15} />} onClick={() => setSelected(job.id)} />
          {canAccessPage(currentUser, 'alerts', 'write') && isActiveDiagnosticJob(job) ? <Button
            aria-label={`取消诊断 ${job.id}`} icon={<X size={15} />}
            disabled={history.refreshing || !!history.error || Boolean(job.cancellation_requested_at)} onClick={() => onCancel(job)} /> : null}
        </Space> },
      ]} />
    <Modal title="不可变尝试证据" open={!!attemptTarget} footer={null} destroyOnHidden
      onCancel={() => setSelected(undefined)} width={620}>
      <Descriptions size="small" column={1} items={[
        { key: 'job', label: '任务', children: attemptTarget?.id },
        { key: 'actor', label: '提交人', children: attemptTarget?.operator },
        { key: 'reason', label: '提交原因', children: attemptTarget?.reason },
        { key: 'grant', label: '授权版本', children: attemptTarget?.grant_revision ?? '未授权' },
      ]} />
      <Typography.Paragraph type="secondary">该任务最多 3 次尝试，按执行记录展示。</Typography.Paragraph>
      <ResourceFailure title="尝试证据" {...attempts} retained={!!attempts.data} />
      {attempts.loading && <Skeleton active />}
      {attempts.data && <List size="small" dataSource={attempts.data} locale={{ emptyText: '暂无执行尝试' }} renderItem={(item) => <List.Item>
        <List.Item.Meta title={<Space><span>尝试 {item.attempt_number ?? '-'} · {item.status}</span><span>{item.summary}</span></Space>}
          description={<><p>{item.error_code ?? '-'} · {formatPlatformDateTime(item.started_at)}</p><pre className="redacted-payload">{JSON.stringify(item.evidence, null, 2)}</pre></>} />
      </List.Item>} />}
    </Modal>
  </section>;
}
