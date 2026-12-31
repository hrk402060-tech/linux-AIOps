import type { ReactNode } from 'react';
import { Descriptions, Space, Tag } from 'antd';
import type {
  KnowledgeLoopStatus, KnowledgeRoundStatus, KnowledgeSchedulerStatus,
  KnowledgeSyncRound, SchedulerStatus, SystemStatus,
} from '../api/system';
import { formatPlatformDateTime } from '../utils/platformPreferences';

const duration = (seconds: number) => seconds >= 3600 ? `${Math.round(seconds / 3600)} 小时`
  : seconds >= 60 ? `${Math.round(seconds / 60)} 分钟` : `${seconds} 秒`;
const roundLabels: Record<KnowledgeRoundStatus, string> = {
  running: '同步中', succeeded: '成功', partial: '部分成功',
  failed: '失败', no_records: '无记录', unknown: '未知',
};
const roundColors: Record<KnowledgeRoundStatus, string> = {
  running: 'processing', succeeded: 'success', partial: 'warning',
  failed: 'error', no_records: 'default', unknown: 'default',
};
const loopLabels: Record<KnowledgeLoopStatus, string> = { running: '运行中', stopped: '已停止', unknown: '未知' };
const loopColors: Record<KnowledgeLoopStatus, string> = { running: 'success', stopped: 'error', unknown: 'default' };
const isRoundStatus = (value: unknown): value is KnowledgeRoundStatus =>
  typeof value === 'string' && Object.prototype.hasOwnProperty.call(roundLabels, value);
const isLoopStatus = (value: unknown): value is KnowledgeLoopStatus =>
  typeof value === 'string' && Object.prototype.hasOwnProperty.call(loopLabels, value);
const count = (value: number | null | undefined) =>
  typeof value === 'number' && Number.isFinite(value) ? String(value) : '—';
function platformHealth(health: SystemStatus['health']): ReactNode {
  if (!health) return <Tag>未提供</Tag>;
  switch (health.status) {
    case 'healthy': return <Tag color="success">健康</Tag>;
    case 'degraded': return <Tag color="warning">降级</Tag>;
    case 'unavailable': return <Tag color="error">不可用</Tag>;
    default: return <Tag>未知</Tag>;
  }
}
function loopStatus(loop: SchedulerStatus | undefined, failure: string) {
  if (!loop) return '—';
  const failed = loop.status === 'stopped' || loop.status === 'error';
  return <>
    <Tag color={failed ? 'error' : loop.status === 'running' ? 'success' : 'default'}>
      {({ stopped: '已停止', running: '正常', waiting: '等待首次运行', error: failure })[loop.status]}
    </Tag>
    {loop.last_success_at && <div>最近成功 {formatPlatformDateTime(loop.last_success_at)}</div>}
    {loop.last_error_at && <div>最近异常 {formatPlatformDateTime(loop.last_error_at)}</div>}
  </>;
}
function knowledgeLoop(loop: KnowledgeSchedulerStatus | undefined): ReactNode {
  if (!loop) return '—';
  if (loop.loop_status === undefined || loop.loop_status === null) return loopStatus(loop, '同步异常');
  const status: KnowledgeLoopStatus = isLoopStatus(loop.loop_status) ? loop.loop_status : 'unknown';
  const legacyFailure = loop.status === 'error' ? '同步异常'
    : loop.status === 'stopped' && status !== 'stopped' ? '已停止' : null;
  return <Space wrap size={4}>
    <Tag color={loopColors[status]}>{loopLabels[status]}</Tag>
    {legacyFailure && <Tag color="error">{legacyFailure}</Tag>}
  </Space>;
}
function roundResult(round: KnowledgeSyncRound | null | undefined): ReactNode {
  const basis = round?.basis;
  if (!round || (basis !== 'runtime' && basis !== 'persisted' && basis !== 'history')) {
    return <><Tag>未知</Tag><div>同步结果暂不可用</div></>;
  }
  const counts = `成功 ${count(round.success_count)} / 失败 ${count(round.failed_count)} / 未完成 ${count(round.unfinished_count)}`;
  const status: KnowledgeRoundStatus = isRoundStatus(round.status) ? round.status : 'unknown';
  if (basis === 'history') {
    if (status === 'no_records') {
      return <><Tag>{roundLabels.no_records}</Tag><div>暂无在线同步记录</div></>;
    }
    const historicalTime = round.started_at || round.finished_at
      ? `历史记录时间：开始 ${formatPlatformDateTime(round.started_at)} · 完成 ${formatPlatformDateTime(round.finished_at)}`
      : null;
    return <>
      <Tag>未知</Tag>
      <div>历史记录为最近时段的在线记录（可能含手动），不推断整轮</div>
      <div>{`历史记录：${counts}`}</div>
      {historicalTime && <div>{historicalTime}</div>}
    </>;
  }
  const interrupted = basis === 'persisted' && status === 'unknown' && !round.finished_at
    && (round.unfinished_count ?? 0) > 0;
  const allSkipped = status === 'no_records' && (round.skipped_count ?? 0) > 0
    && round.planned_count === round.skipped_count;
  const finished = round.finished_at ? `完成 ${formatPlatformDateTime(round.finished_at)}`
    : status === 'running' ? '进行中' : '完成 —';
  return <>
    {interrupted ? <Tag color="warning">上轮未完成</Tag> : <Tag color={roundColors[status]}>{roundLabels[status]}</Tag>}
    {allSkipped && <Tag>全部跳过</Tag>}
    {basis === 'runtime' && round.persistence_failed && <Tag color="warning">当前结果保存未确认</Tag>}
    {interrupted && <div>仅能确认已保存的进度，最终结果未知。</div>}
    {(round.planned_count != null || round.skipped_count != null) && (
      <div>{`计划 ${count(round.planned_count)} / 跳过 ${count(round.skipped_count)}`}</div>
    )}
    <div>{basis === 'persisted' ? counts : `本轮：${counts}`}</div>
    {round.started_at || round.finished_at ? <div>{`开始 ${formatPlatformDateTime(round.started_at)} · ${finished}`}</div> : null}
  </>;
}

export function PlatformStatus({ status }: { status: SystemStatus }) {
  const scheduler = status.diagnostic_scheduler;
  const knowledge = status.schedulers?.knowledge;
  const sections: Array<{ title: string; values: Array<[string, ReactNode]> }> = [
    { title: '平台版本与存储', values: [
      ['平台健康', platformHealth(status.health)],
      ['数据库', <Tag color={status.database_status === 'ok' ? 'success' : 'error'}>{status.database_status === 'ok' ? '正常' : '不可用'}</Tag>],
      ['引擎', status.database_engine], ['结构版本', status.schema_revision ?? '未迁移'],
      ['检查时间', formatPlatformDateTime(status.checked_at)],
    ] },
    { title: '采集与终端', values: [
      ['监控采集周期', duration(status.monitoring_interval_seconds)],
      ['监控调度', loopStatus(status.schedulers?.monitoring, '采集异常')],
      ['知识库同步周期', duration(status.knowledge_sync_interval_seconds)],
      ['知识库调度', knowledgeLoop(knowledge)],
      [knowledge?.round?.basis === 'persisted' ? '最近调度结果' : '本轮同步结果',
        <div>{roundResult(knowledge?.round)}</div>],
      ['最近单源成功', formatPlatformDateTime(knowledge?.last_source_success_at)],
      ['上次整轮成功', formatPlatformDateTime(knowledge?.last_success_at)],
      ['最近异常', formatPlatformDateTime(knowledge?.last_error_at)],
      ['SSH 最大并发', `${status.terminal.max_connections} 个`],
      ['SSH 空闲超时', duration(status.terminal.idle_timeout_seconds)],
      ['SSH 最长会话', duration(status.terminal.max_duration_seconds)],
    ] },
    { title: '安全边界', values: [
      ['扫描模式', status.security.scan_read_only_default ? '只读' : '需检查'],
      ['AI 直接执行', status.security.ai_direct_execution ? '允许' : '禁止'],
      ['凭据加密', status.security.credential_encryption], ['认证方式', status.security.authentication],
    ] },
    { title: '诊断调度', values: [
      ['调度器', ({ running: '运行中', stale: '心跳过期', error: '异常', disabled: '已停用' } as const)[scheduler.status]],
      ['最近心跳', formatPlatformDateTime(scheduler.last_loop_at)],
      ['排队 / 执行中', `${scheduler.queued ?? '—'} / ${scheduler.running ?? '—'}`],
      ['重试等待 / 活动槽位', `${scheduler.retry_wait ?? '—'} / ${scheduler.active_slots ?? '—'}`],
      ['最近错误', <>
        {scheduler.counts_available === false && <Tag color="error">队列统计不可用</Tag>}
        {scheduler.last_error ?? (scheduler.counts_available === false ? null : '无')}
      </>],
    ] },
  ];
  return <div className="system-grid">{sections.map((section) => <section key={section.title} className="ops-panel">
    <h2>{section.title}</h2>
    <Descriptions size="small" column={1} items={section.values.map(([label, children]) => ({ key: label, label, children }))} />
  </section>)}</div>;
}
