import { Activity, Bell, Server, ShieldAlert, TriangleAlert } from 'lucide-react';

import type { FleetCounts, FleetFilter } from './fleetSelection';

export function FleetSummary({ counts, filter, onChange }: {
  counts: FleetCounts; filter: FleetFilter; onChange: (value: FleetFilter) => void;
}) {
  const values = [
    { key: 'all', name: '范围内服务器', icon: Server, tone: 'neutral', unit: '台' },
    { key: 'online', name: '在线服务器', icon: Activity, tone: 'normal', unit: '台' },
    { key: 'attention', name: '需要关注', icon: TriangleAlert, tone: 'warning', unit: '台' },
    { key: 'alerts', name: '活动告警', icon: Bell, tone: 'critical', unit: '条' },
    { key: 'vulnerabilities', name: '待处理漏洞', icon: ShieldAlert, tone: 'warning', unit: '项' },
  ] as const;
  return <div className="fleet-kpis" role="group" aria-label="服务器快捷筛选">
    {values.map(({ key, name, icon: Icon, tone, unit }) => <button type="button" key={key}
      title={key === 'attention' && counts.maintenance ? `维护中 ${counts.maintenance} 台未计入` : undefined}
      className={`fleet-kpi is-${counts[key] ? tone : 'neutral'}`} aria-pressed={filter === key}
      onClick={() => onChange(filter === key ? 'all' : key)}>
      <span><Icon size={19} /></span>
      <span className="fleet-count"><small>{name}</small><strong>{counts[key]}<em>{unit}</em></strong></span>
    </button>)}
  </div>;
}
