import { useEffect, useRef, useState } from 'react';
import { Button, Radio, Skeleton, Space, Tag, Tooltip, Typography } from 'antd';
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

function OperatorCommands() {
  const [mode, setMode] = useState('');
  const inputs = '--manifest "$PLAN" --manifest-sha256 "$PLAN_SHA"' + (mode ? ` --expect-mode ${mode}` : '');
  const commands = [
    ['只读预检', `python3 -B scripts/continuity_run.py check ${inputs}`],
    ['按批准批次执行', `python3 -B scripts/continuity_run.py run ${inputs} --confirm "$BATCH_ID"`],
  ] as const;
  return <details>
    <summary style={{ cursor: 'pointer' }}>整集群一键恢复与在线多卷迁移</summary>
    <section aria-label="Linux 受控执行">
      <Radio.Group aria-label="执行方案" value={mode} onChange={event => setMode(event.target.value)}
        style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginBlock: 12 }}>
        <Radio value="">恢复与迁移</Radio>
        <Radio value="cycle">增量复制与回切</Radio>
        <Radio value="mirror">在线磁盘迁移</Radio>
      </Radio.Group>
      {!mode && <>
        <p>整集群恢复：从已核准的原始冷备启动隔离的 libvirt 集群，核验节点、卷和工作负载。</p>
        <p>在线多卷迁移：源端运行时预复制，停写后追平并复核所有卷，再启动目标业务。需预留停写窗口。</p>
        <p>自动接管（takeover）：隔离恢复回执、独立写入栅栏、主备业务入口和数据检查点必须匹配。</p>
        <p>不停机迁移（atomic）：限已接入同一事务目录的协作式对象卷。</p>
      </>}
      {mode === 'cycle' && <p>HAProxy 业务入口 · 独立事务日志 · 主备写入栅栏 · 回切前双端数据核对</p>}
      {mode === 'mirror' && <p>QEMU 运行中虚机 · 1 至 16 块 raw 镜像盘 · 清单锁定期间禁止重启</p>}
      <p>在 Linux 运维机的项目根目录执行。按 docs/continuity-run.md 准备清册路径、独立摘要和批次编号。</p>
      {commands.map(([label, command]) => <div key={label}>
        <strong>{label}</strong>
        <Typography.Paragraph copyable={{ text: command }} style={{ overflowWrap: 'anywhere' }}>
          <code style={{ whiteSpace: 'pre-wrap' }}>{command}</code>
        </Typography.Paragraph>
      </div>)}
      <span>核对执行目录的 events.jsonl 和 result.json。切换结果不明时，先核对两端写入状态。</span>
    </section>
  </details>;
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
    {data && !(data.status === 'invalid' && data.obsolete) && <OperatorCommands />}
  </section>;
}
