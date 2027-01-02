import { useRef, useState } from 'react';
import { Alert, Button, Modal, Select, Space, Table, Tag } from 'antd';
import { ListChecks, RefreshCw, Server } from 'lucide-react';
import { getControls, submitAction, type ControlJob } from '../api/executionNodes';
import { requestId } from '../api/kubernetesRequestId';
import { resourceGeneration } from '../hooks/resourceStore';
import { useResource } from '../hooks/useResource';
import { formatPlatformDateTime } from '../utils/platformPreferences';

const states = { queued: '排队中', claimed: '已领取', done: '已完成', blocked: '已阻止', unknown: '待核实' };
const kinds = { review: '任务核验', preview: '补丁预检', execute: '补丁变更', rollback: '回退预检' };

export function useControls(enabled: boolean) {
  const resource = useResource(['execution', 'control'], getControls, {
    enabled, volatile: true, staleMs: 0, maxAgeMs: 20_000, pollMs: 8000,
  });
  const workers = resource.error ? [] : resource.data?.workers ?? [];
  const pools = [...new Set(workers.map(w => w.pool))].map(value => ({
    value, label: `${value} · ${workers.filter(w => w.pool === value).length} 个进程`,
  }));
  return { ...resource, pools };
}

export function PoolPicker({ pool, control, onChange, disabled }: {
  pool?: string; control: ReturnType<typeof useControls>; onChange: (value: string) => void; disabled: boolean;
}) {
  return <Space wrap>
    <Select aria-label="受信节点池" placeholder="选择受信节点池" value={pool} options={control.pools}
      disabled={disabled} loading={control.loading} onChange={onChange}
      notFoundContent={control.error ? '读取失败' : '无在线工作进程'} style={{ width: 218, maxWidth: '100%' }} />
    <Button aria-label="刷新受信节点" icon={<RefreshCw size={15} />} loading={control.refreshing}
      onClick={() => void control.refresh()} />
    {control.error && <Tag color="error">节点读取失败</Tag>}
  </Space>;
}

function Records({ id, close }: { id?: string; close: () => void }) {
  const control = useControls(true);
  const [pool, setPool] = useState<string>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [sent, setSent] = useState('');
  const lock = useRef(false);
  const available = !!id && !busy && !sent && control.pools.some(entry => entry.value === pool);
  const dispatch = async () => {
    if (!available || lock.current) return;
    const generation = resourceGeneration();
    lock.current = true;
    setBusy(true);
    try {
      const reply = await submitAction('/control/reviews', { id: requestId(), task_id: id, pool });
      if (generation === resourceGeneration()) setSent(reply.id);
    } catch (reason) {
      if (generation === resourceGeneration()) setError(reason instanceof Error ? reason.message : '请核对派发记录');
    } finally {
      if (generation === resourceGeneration()) {
        setBusy(false);
        void control.refresh();
      }
    }
  };
  const jobs = control.error ? [] : (control.data?.jobs ?? []).filter(j => !id || j.reference === id);
  return <Modal open width={920} title={id ? '分布式任务核验' : '受信任务记录'} onCancel={close}
    closable={!busy} maskClosable={!busy} keyboard={!busy} footer={null}>
    <Space direction="vertical" style={{ width: '100%' }}>
      {id ? <Space wrap>
        <PoolPicker pool={pool} control={control} onChange={setPool} disabled={busy || !!sent} />
        <Button type="primary" icon={<ListChecks size={16} />} onClick={() => void dispatch()}
          loading={busy} disabled={!available || !!error}>派发核验</Button>
      </Space> : <Space wrap>
        <span>在线工作进程 {control.data?.workers?.length ?? '—'}</span>
        <Button icon={<RefreshCw size={15} />} onClick={() => void control.refresh()}>刷新记录</Button>
      </Space>}
      {id && <span>仅核对已登记范围或已有报告，不启动采集。</span>}
      {sent && <Alert type="success" message={`核验已派发 · ${sent.slice(0, 8)}`} />}
      {(error || control.error) && <Alert type="warning" message={error || control.error?.message} />}
      <Table<ControlJob> size="small" rowKey="id" scroll={{ x: 740 }} pagination={{ pageSize: 8 }}
        loading={control.loading} dataSource={jobs} columns={[
          { title: '任务', render: (_, j) => `${kinds[j.kind]} · ${j.reference.slice(0, 8)}` },
          { title: '节点池 / 进程', render: (_, j) => `${j.pool} / ${j.worker ?? '待分配'}` },
          { title: '状态', render: (_, j) => <Tag>{states[j.state]}</Tag> },
          { title: '结果', dataIndex: 'message' },
          { title: '派发时间', render: (_, j) => formatPlatformDateTime(j.created_at) },
        ]} />
    </Space>
  </Modal>;
}

export function ControlReview({ id, disabled }: { id?: string; disabled: boolean }) {
  const [open, setOpen] = useState(false);
  return <>
    <Button disabled={disabled} icon={<Server size={15} />} onClick={() => setOpen(true)}>
      {id ? '分布式核验' : '受信任务记录'}
    </Button>
    {open && <Records key={id} id={id} close={() => setOpen(false)} />}
  </>;
}
