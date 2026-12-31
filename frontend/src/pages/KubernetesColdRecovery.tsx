import { useEffect, useRef } from 'react';
import { Button, Skeleton, Space, Tag, Tooltip } from 'antd';
import { RefreshCw } from 'lucide-react';
import { getColdRecovery, type ColdReport, type Continuity, type RecoveryPath } from '../api/kubernetesBackups';
import { ResourceFailure } from '../components/ResourceFailure';
import { useResource } from '../hooks/useResource';
import { formatPlatformDateTime } from '../utils/platformPreferences';

const labels = {
  archived: ['已归档', 'processing'], restored: ['隔离还原校验通过', 'success'],
  unconfigured: ['未配置', 'default'], invalid: ['报告无效', 'error'],
};

function size(bytes: number): string {
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB', 'PiB'];
  const unit = bytes > 0 ? Math.min(5, Math.floor(Math.log2(bytes) / 10)) : 0;
  return `${(bytes / 1024 ** unit).toLocaleString('zh-CN', { maximumFractionDigits: 2 })} ${units[unit]}`;
}

function Details({ report, legacy }: { report: ColdReport; legacy: boolean }) {
  return <div className="k8s-preflight-result">
    <dl>
      <div><dt>归档编号</dt><dd>{report.bundle_id}</dd></div>
      <div><dt>归档大小</dt><dd title={`${report.byte_size} 字节`}>{size(report.byte_size)}</dd></div>
      <div><dt>归档时间</dt><dd>{formatPlatformDateTime(report.archived_at)}</dd></div>
      <div><dt>隔离还原时间</dt><dd>{report.restored_at ? formatPlatformDateTime(report.restored_at) : '尚未还原'}</dd></div>
      <div><dt>节点（含控制面）</dt><dd>{report.node_count}（控制面 {report.control_plane_count}）</dd></div>
      <div><dt>etcd 成员</dt><dd>{report.etcd_count}</dd></div>
      <div><dt>磁盘</dt><dd>{report.disk_count}</dd></div>
      <div><dt>持久卷</dt><dd>{report.volume_count}</dd></div>
      <div className="k8s-helm-wide"><dt>清册 SHA-256</dt><dd><code>{report.inventory_sha256}</code></dd></div>
    </dl>
    {legacy && <span>{report.restored_at ? '集群启动与业务可用性待验收。' : '尚未验证隔离还原和业务可用性。'}</span>}
  </div>;
}

const progress = {
  verified: '重建与迁移回执均已核验', partial: '重建与迁移尚有待核验步骤',
  error: '部分回执无效', not_configured: '尚未配置重建与迁移回执',
};

function PathEvidence({ label, path }: { label: string; path: RecoveryPath }) {
  const completed = path.steps.filter(step => step.status === 'verified').length;
  return <section aria-label={label}>
    <div className="k8s-helm-approval-heading">
      <strong>{label}</strong>
      {path.status === 'error' ? <Tag color="error">回执无效</Tag> :
        path.status === 'not_configured' ? <Tag>未配置</Tag> :
          <Tag color={path.status === 'verified' ? 'success' : 'processing'}>{completed} / {path.steps.length} 项已核验</Tag>}
    </div>
    {path.reason && <p>{path.reason}</p>}
    {!!path.steps.length && <ol>
      {path.steps.map(step => {
        const verified = step.status === 'verified';
        const status = verified ? '已核验' : '待核验';
        return <li key={step.key}>
          <span>{step.label}</span>
          <Tag color={verified ? 'success' : 'default'}>{status}</Tag>
          {step.checked_at && <time dateTime={step.checked_at}>{formatPlatformDateTime(step.checked_at)}</time>}
          {step.detail && step.detail !== status && <small>{step.detail}</small>}
        </li>;
      })}
    </ol>}
  </section>;
}

function ContinuityEvidence({ value }: { value: Continuity }) {
  return <section aria-label="重建与迁移回执">
    <div className="k8s-helm-approval-heading"><h3>重建与迁移回执</h3><span>{progress[value.status]}</span></div>
    {value.reason && <p>{value.reason}</p>}
    <div className="k8s-continuity">
      <PathEvidence label="集群重建" path={value.rebuild} />
      <PathEvidence label="集群迁移" path={value.migration} />
    </div>
  </section>;
}

export function useBackupReload(reload: number, refresh: () => Promise<void>): void {
  const seen = useRef(reload);
  useEffect(() => {
    if (seen.current !== reload) {
      seen.current = reload;
      void refresh();
    }
  }, [reload, refresh]);
}

export function useColdRecovery(clusterId: string, revision: number, reload: number) {
  const query = useResource(['kubernetes', 'cold-recovery', clusterId, revision],
    signal => getColdRecovery(clusterId, revision, signal),
    { staleMs: 10_000, maxAgeMs: 60_000, cancelOnUnmount: true });
  useBackupReload(reload, query.refresh);
  return query;
}

export function KubernetesColdRecovery({ query }: { query: ReturnType<typeof useColdRecovery> }) {
  const { data } = query;
  return <section className="k8s-backup-registry" aria-label="整集群冷备">
    <div className="k8s-helm-approval-heading">
      <Space wrap><h3>整集群冷备</h3>
        {data && <Tag color={labels[data.status][1]}>{labels[data.status][0]}</Tag>}
      </Space>
      <Tooltip title="刷新整集群冷备">
        <Button aria-label="刷新整集群冷备" size="small" icon={<RefreshCw size={15} />}
          loading={query.refreshing} disabled={query.loading} onClick={() => void query.refresh()} />
      </Tooltip>
    </div>
    <ResourceFailure title="整集群冷备" {...query} retained={!!data} />
    {query.loading && <Skeleton active title={false} paragraph={{ rows: 1 }} />}
    {data?.reason && <div>{data.reason}</div>}
    {data?.report && <Details report={data.report} legacy={!data.continuity} />}
    {data?.continuity && <ContinuityEvidence value={data.continuity} />}
  </section>;
}
