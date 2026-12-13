import { useId, useState } from 'react';
import { Button, Empty, Pagination, Tooltip } from 'antd';
import { ChevronDown, History, Pencil } from 'lucide-react';
import type { SecurityEvent } from '../../api/events';
import { formatPlatformDateTime } from '../../utils/platformPreferences';

export const eventPageSize = 20;
export const statuses: Record<string, string> = {
  open: '待处理', acknowledged: '已确认', in_progress: '处理中', closed: '已关闭',
};
export const sources: Record<string, string> = {
  monitoring: '服务器监控', alert: '告警记录', scan: '漏洞扫描', vulnerability: '漏洞风险', knowledge: '知识库同步',
};
export const levels: Record<string, string> = { critical: '严重', high: '高危', medium: '中危', low: '低危' };

interface Actions {
  onHandle?: (event: SecurityEvent) => void;
  onHistory: (event: SecurityEvent) => void;
}

function groupPage(items: SecurityEvent[]) {
  const groups = new Map<string, SecurityEvent[]>();
  for (const item of items) {
    const { source, asset_id, title, severity, status, recovered } = item;
    const key = JSON.stringify([source, asset_id, title, severity, status, recovered]);
    const group = groups.get(key);
    if (group) group.push(item);
    else groups.set(key, [item]);
  }
  return Array.from(groups.values());
}

function RowActions({ item, onHandle, onHistory }: Actions & { item: SecurityEvent }) {
  return <div className="ops-event-actions">
    {onHandle && <Button size="small" icon={<Pencil size={14} />} aria-label={`处置 ${item.title}`}
      onClick={() => onHandle(item)}>处置</Button>}
    <Tooltip title="处置记录">
      <Button type="text" aria-label={`审计 ${item.title}`} icon={<History size={16} />} onClick={() => onHistory(item)} />
    </Tooltip>
  </div>;
}

function EventGroup({ items, ...actions }: Actions & { items: SecurityEvent[] }) {
  const [expanded, setExpanded] = useState(false);
  const id = useId();
  const first = items[0];
  const grouped = items.length > 1;
  return <li>
    <div className="ops-event-row">
      <div className="ops-event-title">
        <strong>{first.title}</strong>
        <div><span>{first.asset_name}</span><span>{sources[first.source] ?? first.source}</span></div>
      </div>
      <span className={`ops-level level-${first.severity}`}>{levels[first.severity] ?? first.severity}</span>
      <div className="ops-event-state">
        <span className={`state-${first.status}`}>{statuses[first.status] ?? first.status}</span>
        <small className={first.recovered ? 'recovered' : ''}>{first.recovered ? '源已恢复' : '未确认恢复'}</small>
      </div>
      <time dateTime={first.occurred_at}>{grouped && '最近 '}{formatPlatformDateTime(first.occurred_at)}</time>
      {grouped ? <Button type="link" className="ops-event-toggle" aria-controls={id} aria-expanded={expanded}
        aria-label={`${expanded ? '收起' : '展开'} ${first.title} 本页同类 ${items.length} 条`}
        icon={<ChevronDown size={16} />} onClick={() => setExpanded(!expanded)}>本页同类 {items.length} 条</Button>
        : <RowActions item={first} {...actions} />}
    </div>
    {grouped && <ul id={id} className="ops-occurrences" hidden={!expanded}>
      {expanded && items.map((item, index) => <li key={item.id}>
        <time dateTime={item.occurred_at}>{index + 1}. {formatPlatformDateTime(item.occurred_at)}</time>
        <RowActions item={item} {...actions} />
      </li>)}
    </ul>}
  </li>;
}

export function ActivityList({ items, total, page, onPage, grouped, onGroup, ...actions }: Actions & {
  items: SecurityEvent[]; total: number; page: number; onPage: (next: number) => void;
  grouped: boolean; onGroup: (grouped: boolean) => void;
}) {
  const groups = groupPage(items);
  return <div className="ops-event-list">
    <div className="ops-event-count">
      <strong>共 {total} 条事件</strong>
      {groups.length !== items.length && <Button type="link" aria-pressed={grouped}
        onClick={() => onGroup(!grouped)}>{grouped ? '逐条显示' : '折叠同类'}</Button>}
    </div>
    <div className="ops-event-columns" aria-hidden="true">
      <span>事件 / 资产与来源</span><span>级别</span><span>处置 / 恢复</span><span>发生时间</span><span>操作</span>
    </div>
    {items.length ? <ul aria-label="事件列表">
      {(grouped ? groups : items.map(item => [item])).map(group =>
        <EventGroup key={group[0].id} items={group} {...actions} />)}
    </ul> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无事件" />}
    <Pagination size="small" responsive hideOnSinglePage current={page} pageSize={eventPageSize} total={total}
      onChange={onPage} showSizeChanger={false} />
  </div>;
}
