import { useState } from 'react';
import { Button, Select, Space } from 'antd';
import { Send } from 'lucide-react';
import { kinds, type Agent } from '../api/executionNodes';

function requestId(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  return [...bytes].map((b, i) => ([4, 6, 8, 10].includes(i) ? '-' : '') + b.toString(16).padStart(2, '0')).join('');
}

export function ExecutionDispatch({ nodes, busy, submit }: {
  nodes: Agent[]; busy: boolean; submit: (path: string, payload: object) => void;
}) {
  const [kind, setKind] = useState<keyof typeof kinds>('host');
  const [target, setTarget] = useState<string>();
  const [alias, setAlias] = useState<string>();
  const enabled = nodes.filter(n => n.enabled);
  const pools = [...new Set(enabled.map(n => n.pool))];
  const options = [...pools.map(pool => ({ label: `${pool} · 任一可用节点`, value: `pool:${pool}` })),
    ...enabled.map(n => ({ label: `${n.pool} · ${n.name}${n.online ? '' : '（离线）'}`, value: n.id }))];
  const recipients = enabled.filter(n => target === `pool:${n.pool}` || n.id === target);
  const field = { service: 'services', archive: 'archives', business: 'businesses', batch: 'batches' } as const;
  const aliases = [...new Set(recipients.flatMap(n => kind === 'host' ? [] : n.capabilities[field[kind]] ?? []))];
  const valid = !!recipients.length && (kind === 'host' || (!!alias && aliases.includes(alias)));
  return <Space wrap>
    <Select aria-label="任务类型" style={{ width: 132 }} value={kind}
      onChange={value => { setKind(value); setAlias(undefined); }}
      options={Object.entries(kinds).map(([value, label]) => ({ value, label }))} />
    <Select aria-label="派发目标" placeholder="选择节点或节点池" style={{ width: 224 }} value={recipients.length ? target : undefined}
      options={options} onChange={value => { setTarget(value); setAlias(undefined); }} />
    {kind !== 'host' && <Select aria-label="任务目标别名" placeholder="选择已登记的别名" style={{ width: 190 }}
      value={alias && aliases.includes(alias) ? alias : undefined} onChange={setAlias}
      options={aliases.map(value => ({ value, label: value }))} notFoundContent="所选节点还未上报可用别名" />}
    <Button type="primary" icon={<Send size={15} />} disabled={!valid || busy} onClick={() => {
      if (valid) submit('/jobs', { id: requestId(), kind, pool: recipients[0].pool,
        node_id: target?.startsWith('pool:') ? null : target, alias: kind === 'host' ? null : alias });
    }}>派发任务</Button>
  </Space>;
}
