import { useEffect, useRef, useState } from 'react';
import { Alert, Button, Checkbox, Modal, Radio, Space, Switch, Table, Tag } from 'antd';
import { ArrowLeft, Plus, RefreshCw, Server } from 'lucide-react';
import type { PatchAdvice } from '../api/patches';
import { getFleet, getFleetHistory, submitFleet, type CreateFleet, type FleetCommand, type FleetSummary } from '../api/patchFleets';
import { requestId } from '../api/kubernetesRequestId';
import { ApiError } from '../api/client';
import { useResource } from '../hooks/useResource';
import { denyResource, resourceGeneration } from '../hooks/resourceStore';
import { formatPlatformDateTime } from '../utils/platformPreferences';
import type { BatchAuthority } from './PatchBatch';
import { PatchWave, stage } from './PatchWave';
import { PoolPicker, useControls } from './ControlPool';

type Advice = Pick<PatchAdvice, 'asset_name' | 'asset_id' | 'package_name' | 'batch_packages' | 'id' | 'cve_id'>;
type Props = { rows: Advice[]; approvals: Map<string, BatchAuthority>; disabled: boolean };

function Selection({ rows, approvals, disabled, create }: Props & { create: (body: CreateFleet) => void }) {
  const [selected, setSelected] = useState<string[]>([]);
  const [size, setSize] = useState(1);
  const available = rows.filter(row => approvals.get(row.id)?.batch_finding_ids?.length);
  const hosts = new Map<string, { name: string; ids: string[]; packages: string[] }>();
  for (const id of selected) {
    const row = available.find(item => item.id === id);
    if (!row) continue;
    const host = hosts.get(row.asset_id) ?? { name: row.asset_name, ids: [], packages: [] };
    host.ids.push(...(approvals.get(id)?.batch_finding_ids ?? []));
    host.packages.push(...(row.batch_packages?.map(p => p.name) ?? [row.package_name]));
    hosts.set(row.asset_id, host);
  }
  const groups = [...hosts.values()];
  const invalid = groups.some(host => host.ids.length > 12 || host.ids.length !== new Set(host.packages).size);
  const changed = selected.some(id => !available.some(row => row.id === id));
  const valid = !disabled && !invalid && !changed && groups.length >= 2 && groups.length <= 12;
  return <>
    <Space wrap>
      <strong>每批台数</strong>
      <Radio.Group aria-label="每批台数" optionType="button" size="small" options={[1, 2, 3]} value={size}
        disabled={disabled} onChange={e => setSize(Number(e.target.value))} />
      <span>已选 {groups.length} / 12 台</span>
      <Button type="primary" icon={<Plus size={16} />} disabled={!valid}
        onClick={() => create({ id: requestId(), groups: groups.map(group => group.ids), size })}>创建计划</Button>
      {!!selected.length && <Button type="link" disabled={disabled} onClick={() => setSelected([])}>清空选择</Button>}
    </Space>
    {changed || invalid ? <Alert type="warning" message={changed ? '建议已变化，请清空后重选' : '每台限 1 至 12 个不同的软件包'} /> : null}
    {groups.length > 0 && <Space wrap>{groups.map((host, i) =>
      <Tag key={host.name}>第 {Math.floor(i / size) + 1} 批 · {host.name} · {host.ids.length} 包</Tag>)}</Space>}
    <Table<Advice> size="small" pagination={{ pageSize: 5, hideOnSinglePage: true, showSizeChanger: false }} rowKey="id"
      dataSource={available} locale={{ emptyText: '暂无可分批的建议' }} tableLayout="fixed" style={{ overflowWrap: 'anywhere' }}
      columns={[
        { title: '主机（至少 2 台）', render: (_, row) => <Checkbox checked={selected.includes(row.id)}
          aria-label={`选择 ${row.asset_name} · ${row.package_name}`} disabled={disabled || (hosts.size >= 12 && !hosts.has(row.asset_id))}
          onChange={event => setSelected(event.target.checked ? [...selected, row.id] : selected.filter(id => id !== row.id))}>
          {row.asset_name}</Checkbox> },
        { title: '软件包', render: (_, row) => row.batch_packages?.map(p => p.name).join('、') ?? row.package_name },
        { title: '漏洞编号', dataIndex: 'cve_id' },
      ]} />
  </>;
}

function History({ disabled, show }: { disabled: boolean; show: (id: string) => void }) {
  const [page, setPage] = useState(1);
  const history = useResource(['patches', 'fleets', page], signal => getFleetHistory(page, signal),
    { staleMs: 0, maxAgeMs: 30_000, volatile: true, pollMs: 15_000 });
  return <>
    <Space><strong>计划记录</strong><Button size="small" icon={<RefreshCw size={14} />} aria-label="刷新计划"
      loading={history.refreshing} onClick={() => void history.refresh()} /></Space>
    {history.error && <Alert type="error" message={history.error.message} />}
    {history.data || history.loading ? <Table<FleetSummary> size="small" rowKey="id" loading={history.loading}
      dataSource={history.data?.items} scroll={{ x: 645 }} pagination={{ current: page, total: history.data?.total,
        pageSize: 5, hideOnSinglePage: true, showSizeChanger: false, onChange: setPage }} columns={[
        { title: '计划', render: (_, row) => `${row.id.slice(0, 8)} · ${row.total_hosts} 台` },
        { title: '创建人', dataIndex: 'owner' }, { title: '状态', render: (_, row) => stage(row) },
        { title: '更新时间', render: (_, row) => formatPlatformDateTime(row.updated_at) },
        { title: '操作', render: (_, row) => <Button size="small" disabled={disabled || !!history.error}
          onClick={() => show(row.id)}>查看批次</Button> },
      ]} /> : null}
  </>;
}

function Panel({ rows, approvals, disabled }: Props) {
  const [uid, setUid] = useState('');
  const [remote, setRemote] = useState(false);
  const [pool, setPool] = useState<string>();
  const control = useControls(remote && !!uid);
  const unavailable = remote && !control.pools.some(entry => entry.value === pool);
  const [busy, setBusy] = useState(false);
  const [issue, setIssue] = useState('');
  const pending = useRef<AbortController>();
  const detail = useResource(['patches', 'fleet', uid], signal => getFleet(uid, signal), {
    enabled: !!uid, staleMs: 0, maxAgeMs: 30_000, volatile: true,
    pollMs: data => ['checking', 'running'].includes(data?.state ?? '') ? 2000 : 15_000,
  });
  useEffect(() => () => { pending.current?.abort(); }, []);
  const send = async (body: CreateFleet | FleetCommand) => {
    if (disabled || pending.current) return;
    const signal = new AbortController();
    pending.current = signal;
    const generation = resourceGeneration();
    const live = () => !signal.signal.aborted && resourceGeneration() === generation;
    setIssue(''); setBusy(true);
    try {
      const result = await submitFleet(uid, body, signal.signal);
      if (live()) {
        setUid(result.id);
        if (uid) void detail.refresh();
      }
    } catch (error) {
      if (!live()) return;
      if (error instanceof ApiError && [401, 403].includes(error.status)) denyResource('patches', error);
      else {
        setIssue(error instanceof Error ? error.message : '提交结果未知，请核对原计划');
        if ('id' in body && !(error instanceof ApiError)) setUid(body.id);
        else void detail.refresh();
      }
    } finally {
      pending.current = undefined;
      if (live()) setBusy(false);
    }
  };
  const show = (id: string) => { setUid(id); setIssue(''); setPool(undefined); setRemote(false); };
  const locked = disabled || busy;
  const value = detail.data;
  return <div style={{ display: 'grid', gap: 14, gridTemplateColumns: 'minmax(0, 1fr)' }}>
    {issue && <Alert type="warning" showIcon message={issue} />}
    {uid ? <>
      <Space wrap>
        <Button icon={<ArrowLeft size={15} />} disabled={busy} onClick={() => show('')}>计划记录</Button>
        <strong>计划 {uid.slice(0, 8)}</strong>
        <Button aria-label="刷新批次" icon={<RefreshCw size={15} />} loading={detail.refreshing || detail.loading}
          onClick={() => void detail.refresh()} />
      </Space>
      {detail.error && <Alert type="error" message={detail.error.message} />}
      {value?.id === uid && !['complete', 'rolled_back', 'uncertain'].includes(value.state) && <Space wrap>
        <Switch aria-label="使用受信节点池" checked={remote} disabled={locked || ['checking', 'running'].includes(value.state)}
          onChange={checked => { setRemote(checked); setPool(undefined); }} />
        <span>{remote ? '受信节点池' : '本机处理'}</span>
        {remote && <PoolPicker control={control} disabled={locked || ['checking', 'running'].includes(value.state)}
          pool={pool} onChange={setPool} />}
      </Space>}
      {value && value.id === uid && <PatchWave key={`${uid}/${value.version}`} fleet={value}
        disabled={locked || detail.refreshing || !!detail.error || (unavailable && !value.stalled)}
        submit={command => void send(remote && command.action !== 'freeze' ? { ...command, pool } : command)} />}
    </> : <>
      <Selection rows={rows} approvals={approvals} disabled={locked} create={body => void send(body)} />
      <History disabled={locked} show={show} />
    </>}
  </div>;
}

export function PatchFleet(props: Props) {
  const [open, setOpen] = useState(false);
  return <>
    <Button icon={<Server size={16} />} disabled={props.disabled} onClick={() => setOpen(true)}>多机分批</Button>
    <Modal open={open} title="多机分批补丁" footer={null} width={850} onCancel={() => setOpen(false)}
      destroyOnHidden maskClosable={false}>
      {open && <Panel {...props} />}
    </Modal>
  </>;
}
