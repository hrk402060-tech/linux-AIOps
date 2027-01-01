import { useState } from 'react';
import { Alert, Button, Pagination, Popconfirm, Skeleton } from 'antd';
import { Check, Copy, Play, RotateCcw, Square, X } from 'lucide-react';
import { getWorkflowData, kinds, statuses, workflowDomain, type Command, type Run, type Step,
  type Workflow } from '../api/automation-workflows';
import { useResource } from '../hooks/useResource';
import { formatPlatformDateTime } from '../utils/platformPreferences';
import { WorkflowGraph } from './WorkflowGraph';

interface Controls {
  disabled: boolean; send: (command: Command) => void;
}

function Actions({ steps, run, disabled, send }: Controls & { steps: Step[]; run: Run }) {
  return steps.map(step => {
    const state = run.states[step.id];
    if (!['ready', 'failed'].includes(state)) return null;
    return <div className="wf-action" key={step.id}>
      <strong>{step.label} · {kinds[step.kind]}</strong>
      <div className="wf-tools">
        {step.kind === 'manual' ? <>
          <Button icon={<X size={14} />} disabled={disabled} danger
            onClick={() => send({ action: 'reject', step_id: step.id })}>不通过</Button>
          <Button type="primary" icon={<Check size={14} />} disabled={disabled}
            onClick={() => send({ action: 'confirm', step_id: step.id })}>{state === 'failed' ? '复核通过' : '核验通过'}</Button>
        </> : <Button icon={<RotateCcw size={14} />} disabled={disabled}
          onClick={() => send({ action: 'retry', step_id: step.id })}>重试检查</Button>}
      </div>
    </div>;
  });
}

function Events({ steps, run }: { steps: Step[]; run: Run }) {
  return <ol className="wf-events">
    <li>{formatPlatformDateTime(run.started_at)} · {run.started_by} 启动流程</li>
    {run.events.map((event, index) => <li key={index} data-status={event.passed ? 'passed' : 'failed'}>
      <time>{formatPlatformDateTime(event.at)} · {event.actor}</time>
      <span>{steps.find(step => step.id === event.step_id)?.label}：{event.message}</span>
    </li>)}
    {run.stopped_at && <li>{formatPlatformDateTime(run.stopped_at)} · {run.stopped_by} 终止流程</li>}
  </ol>;
}

interface Props extends Controls {
  item: Workflow; scope: string; duplicate: () => void;
}

export function WorkflowRun({ item, disabled, send, duplicate, scope }: Props) {
  const [number, setNumber] = useState<number | null>(null);
  const latest = item.run;
  const past = !!number && !!latest && number !== latest.number;
  const history = useResource([workflowDomain, scope, item.id, number],
    signal => getWorkflowData<Run>(`/${item.id}/runs/${number}`, signal),
    { enabled: past, volatile: true, staleMs: 0, maxAgeMs: 60_000 });
  const run = past ? history.data : latest;
  const active = run?.status === 'waiting' || run?.status === 'failed';
  return <section className="wf-run">
    <header>
      <h3>{item.name}</h3>
      <div className="wf-tools">
        <Button icon={<Copy size={14} />} disabled={disabled} onClick={duplicate}>复制编排</Button>
        {!past && (active
          ? <Popconfirm title="终止本次运行？" okText="终止" cancelText="返回" onConfirm={() => send({ action: 'cancel' })}>
            <Button disabled={disabled} danger icon={<Square size={14} />}>终止运行</Button>
          </Popconfirm>
          : <Button type="primary" icon={<Play size={14} />} disabled={disabled} onClick={() => send({ action: 'start' })}>
            启动流程</Button>)}
      </div>
    </header>
    {latest && <header>
      <strong>运行历史 · 第 {number ?? latest.number} 次 {run && `· ${statuses[run.status]}`}</strong>
      <Pagination size="small" simple hideOnSinglePage total={latest.number} pageSize={1}
        current={number ?? latest.number} onChange={n => setNumber(n === latest.number ? null : n)} />
    </header>}
    {past && history.error && <Alert message={history.error.message} type="warning"
      action={<Button onClick={() => void history.refresh()}>重试</Button>} />}
    {past && history.loading ? <Skeleton active /> : (!past || run) && <WorkflowGraph steps={item.steps} run={run} />}
    {!past && run && active && <Actions steps={item.steps} run={run} disabled={disabled} send={send} />}
    {run && <Events steps={item.steps} run={run} />}
  </section>;
}
