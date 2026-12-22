import { Skeleton, Timeline } from 'antd';
import type { IncidentStatus } from '../api/incidents';
import type { UserRole } from '../api/auth';
import { useIncidentTimeline } from '../hooks/useIncidentResources';
import { formatPlatformDateTime } from '../utils/platformPreferences';
import { ResourceFailure } from './ResourceFailure';

const labels: Record<IncidentStatus, string> = {
  open: '待确认', acknowledged: '已确认', in_progress: '处理中', resolved: '人工登记完成', closed: '人工关闭',
};
const colors: Record<IncidentStatus, string> = {
  open: 'red', acknowledged: 'gold', in_progress: 'blue', resolved: 'default', closed: 'default',
};

export function IncidentTimeline({ history }: { history: ReturnType<typeof useIncidentTimeline> }) {
  return <>
    <ResourceFailure title="处置时间线" {...history} retained={!!history.data} />
    {history.loading && <Skeleton active title={false} paragraph={{ rows: 2 }} />}
    {history.data && (history.data.length ? <Timeline items={history.data.map(entry => ({
      color: colors[entry.status], children: <div className="timeline-entry">
        <strong>{labels[entry.status]}</strong><span>{entry.note}</span>
        <small>{entry.operator} · {formatPlatformDateTime(entry.created_at)}</small>
      </div>,
    }))} /> : <p>暂无处置记录。</p>)}
  </>;
}

export function IncidentTimelinePanel({ id, role }: { id: string; role: UserRole }) {
  const history = useIncidentTimeline(id, role);
  return <IncidentTimeline history={history} />;
}
