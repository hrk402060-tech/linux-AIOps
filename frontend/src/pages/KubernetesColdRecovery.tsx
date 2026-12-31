import { useEffect, useRef } from 'react';
import { Button, Skeleton, Space, Tag, Tooltip } from 'antd';
import { RefreshCw } from 'lucide-react';
import { getColdRecovery, type ColdReport } from '../api/kubernetesBackups';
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

function Details({ report }: { report: ColdReport }) {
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
    <span>{report.restored_at ? '集群启动与业务可用性待验收。' : '尚未验证隔离还原和业务可用性。'}</span>
  </div>;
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
    {data?.report && <Details report={data.report} />}
  </section>;
}
