import { useEffect, useState } from 'react';
import { Alert, Button, Input, Space, Table, Tag } from 'antd';
import { ListChecks, RotateCcw, Server } from 'lucide-react';
import type { Fleet, FleetCommand, FleetHost, FleetSummary } from '../api/patchFleets';
import { formatPlatformDateTime } from '../utils/platformPreferences';

const labels: Record<string, string> = {
  checking: '预检中', running: '进行中', applied: '更新已核实', rolled_back: '回退已核实', pending: '待预检',
  ready: '待确认', blocked: '已阻止', complete: '更新已核实', uncertain: '待核实',
};
export function stage(fleet: FleetSummary) {
  return `${fleet.rollback ? '反序回退' : '更新'} · ${labels[fleet.state] ?? '状态未知'}`;
}

type Props = { fleet: Fleet; disabled: boolean; submit: (command: FleetCommand) => void };

function Confirm({ fleet, disabled, submit }: Props) {
  const [confirmation, setConfirmation] = useState('');
  const [reason, setReason] = useState('');
  const phrase = fleet.stalled ? '冻结超时批次' : fleet.rollback ? '确认本批回退' : '确认本批更新';
  const expires = Date.parse(fleet.expires_at ?? '');
  const [expired, setExpired] = useState(() => !Number.isFinite(expires) || expires <= Date.now());
  useEffect(() => {
    if (expired || fleet.stalled) return;
    const timer = window.setTimeout(() => setExpired(true), Math.max(0, expires - Date.now()));
    return () => window.clearTimeout(timer);
  }, [expires, expired, fleet.stalled]);
  if (!fleet.stalled && (expired || !fleet.mine)) return <Alert type="warning"
    message={expired ? '本批预检已过期，请重新预检' : '仅本批预检人可以确认，请重新预检'} />;
  const valid = !disabled && confirmation.trim() === phrase && reason.trim().length >= 2;
  const note = fleet.stalled ? '冻结仅阻止后续派发，不能中止远端事务。请先核对服务器状态。'
    : `预检有效至 ${formatPlatformDateTime(fleet.expires_at!)}。${fleet.rollback ? '回退可能重新引入漏洞。' : ''}`;
  return <>
    <Alert type="warning" showIcon message={note} description={`请输入确认文本：${phrase}`} />
    <Input.TextArea aria-label="本批原因" placeholder="本批原因（2 至 1000 个字符）" maxLength={1000} rows={2}
      value={reason} onChange={e => setReason(e.target.value)} />
    <Space wrap>
      <Input aria-label="本批确认文本" placeholder={phrase} autoComplete="off" value={confirmation}
        onChange={e => setConfirmation(e.target.value)} />
      <Button danger type="primary" disabled={!valid} icon={<Server size={15} />} onClick={() => {
        if (valid && (fleet.stalled || expires > Date.now())) submit({ action: fleet.stalled ? 'freeze' : 'execute',
          reason: reason.trim(), confirmation: phrase, version: fleet.version });
      }}>{phrase}</Button>
    </Space>
  </>;
}

export function PatchWave({ fleet, submit, disabled }: Props) {
  const active = ['running', 'checking'].includes(fleet.state);
  const retry = ['pending', 'ready', 'blocked'].includes(fleet.state);
  return <>
    <Space wrap><strong>{stage(fleet)}</strong>
      {fleet.wave.length > 0 && <span>本批：{fleet.wave.map(index => fleet.hosts[index].name).join(' → ')}</span>}
    </Space>
    {fleet.issue && <Alert type="error" showIcon message={fleet.issue} />}
    {!fleet.issue && fleet.state === 'uncertain' && <Alert type="error" message="本批结果待核实，禁止重试" />}
    {active && <Alert type="info" message="正在逐台核对，关闭窗口不会中断已提交的批次。" />}
    <Table<FleetHost> size="small" dataSource={fleet.hosts} rowKey="asset_id" pagination={false}
      scroll={{ x: 650, y: 310 }} style={{ overflowWrap: 'anywhere' }} columns={[
        { title: '主机', render: (_, host, i) => <><strong>{host.name}</strong>
          {fleet.wave.includes(i) && <Tag color="blue">本批</Tag>}</> },
        { title: '软件包及版本', render: (_, host) => host.packages.map(p =>
          <div key={p.name}>{p.name} {p.before} → {p.after} {p.manager?.toUpperCase()} {p.arch}</div>) },
        { title: '最近回读', render: (_, host) => host.packages.map(p =>
          <div key={p.name}>{host.observed?.[p.name]?.join(' · ') ?? '—'}</div>) },
        { title: '状态', render: (_, host, i) => active && fleet.current === i ? labels[fleet.state]
          : host.state === 'pending' ? '未更新' : labels[host.state] ?? '状态未知' },
      ]} />
    <Space wrap>
      {retry && <Button icon={<ListChecks size={15} />} disabled={disabled}
        onClick={() => submit({ action: 'preview', version: fleet.version })}>
        {fleet.state === 'pending' ? '预检本批' : '重新预检'}</Button>}
      {fleet.can_rollback && <Button danger icon={<RotateCcw size={15} />} disabled={disabled}
        onClick={() => submit({ action: 'rollback', version: fleet.version })}>转入反序回退预检</Button>}
    </Space>
    {(fleet.state === 'ready' || fleet.stalled) && <Confirm {...{ fleet, submit, disabled }} />}
    {['complete', 'rolled_back'].includes(fleet.state) &&
      <Alert type="success" showIcon message="软件包版本已核实，请检查业务服务并复扫。" />}
  </>;
}
