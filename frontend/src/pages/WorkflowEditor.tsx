import { useState } from 'react';
import { Alert, Button, Checkbox, Input, Select } from 'antd';
import { Plus, Save, Trash2 } from 'lucide-react';
import { kinds, type Definition, type Step } from '../api/automation-workflows';
import { layout, WorkflowGraph } from './WorkflowGraph';
import { GroupSelector } from './WorkflowGroups';
import { businessKinds } from '../api/executionNodes';

const validAlias = /^[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}$/;

function createDraft(source?: Definition): Definition {
  const id = Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2, '0')).join('');
  return { id, name: source ? `${source.name.slice(0, 55)} 副本` : '', steps: source?.steps ?? [
    { id: 's1', kind: 'health', label: '调度健康检查', depends_on: [] },
    { id: 's2', kind: 'manual', label: '管理员核验', depends_on: ['s1'] },
  ] };
}

function StepEditor({ steps, current, change, scope }: {
  steps: Step[]; current: Step; change: (update: Partial<Step>) => void; scope: string;
}) {
  const depends = current.depends_on;
  return <>
    <div className="wf-fields">
      <label>步骤 {steps.indexOf(current) + 1} 名称<Input aria-label="步骤名称" maxLength={60}
        value={current.label} onChange={event => change({ label: event.target.value })} /></label>
      <label>任务类型<Select aria-label="任务类型" value={current.kind}
        options={Object.entries(kinds).map(([value, label]) => ({ label, value,
          disabled: value === 'asset_group' && steps.some(step => step !== current && step.kind === value) }))}
        onChange={kind => change(kind === 'asset_group'
          ? { kind, task: undefined, asset_ids: [], group_name: '', when: 'success' }
          : { kind, asset_ids: undefined, group_name: undefined,
            task: kind === 'distributed' ? { kind: 'business', pool: '', alias: '', auto_collect: true } : undefined })} /></label>
    </div>
    {current.kind === 'asset_group' && <GroupSelector scope={scope} step={current} change={change} />}
    {current.task && <div className="wf-fields">
      <label>业务类型<Select aria-label="业务类型" value={current.task.kind}
        options={Object.entries(businessKinds).map(([value, label]) => ({ value, label }))}
        onChange={kind => change({ task: { ...current.task!, kind, alias: '' } })} /></label>
      <label>节点池<Input aria-label="业务节点池" maxLength={48} value={current.task.pool}
        onChange={e => change({ task: { ...current.task!, pool: e.target.value } })} /></label>
      <label>业务别名<Input aria-label="业务别名" maxLength={48} value={current.task.alias}
        onChange={e => change({ task: { ...current.task!, alias: e.target.value } })} /></label>
    </div>}
    {current.task && <Checkbox checked={current.task.auto_collect ?? false} onChange={e =>
      change({ task: { ...current.task!, auto_collect: e.target.checked } })}>自动核对节点回执</Checkbox>}
    <fieldset className="wf-depends"><legend>前置任务</legend>
      {steps.map((step, i) => step !== current && <Checkbox key={step.id} aria-label={`前置步骤 ${i + 1}`}
        checked={depends.includes(step.id)} onChange={event => {
          const next = event.target.checked ? [...depends, step.id] : depends.filter(id => id !== step.id);
          change({ depends_on: next, when: next.length ? current.when : 'success' });
        }}>{i + 1} · {step.label}</Checkbox>)}
    </fieldset>
    {depends.length > 0 && current.kind !== 'asset_group' && <Checkbox aria-label="前置失败时执行"
      checked={current.when === 'failure'} onChange={event => change({ when: event.target.checked ? 'failure' : 'success' })}>
      前置任务结束后，如有失败则执行（默认全部通过才执行）</Checkbox>}
  </>;
}

interface Props {
  scope: string; source?: Definition; busy: boolean; disabled: boolean; submit: (value: Definition) => void; close: () => void;
}

export function WorkflowEditor({ scope, source, busy, disabled, submit, close }: Props) {
  const [draft, setDraft] = useState(() => createDraft(source));
  const { steps } = draft;
  const [selection, select] = useState(steps[0].id);
  const current = steps.find(step => step.id === selection)!;
  const cyclic = layout(steps).cyclic;
  const change = (update: Partial<Step>) => setDraft({ ...draft,
    steps: steps.map(step => step === current ? { ...step, ...update } : step) });
  const add = () => {
    const id = Array.from({ length: 12 }, (_, i) => `s${i + 1}`).find(id => !steps.some(step => step.id === id))!;
    setDraft({ ...draft, steps: [...steps, { id, label: '人工核验', kind: 'manual', depends_on: [current.id] }] });
    select(id);
  };
  const remove = () => {
    const remaining = steps.filter(step => step !== current).map(step => {
      const parents = step.depends_on.filter(id => id !== selection);
      return { ...step, depends_on: parents, when: parents.length ? step.when : 'success' as const };
    });
    setDraft({ ...draft, steps: remaining });
    select(remaining[0].id);
  };
  return <section className="wf-editor">
    <label>流程名称<Input aria-label="流程名称" placeholder="填写流程名称" maxLength={60}
      value={draft.name} onChange={event => setDraft({ ...draft, name: event.target.value })} /></label>
    <div className="wf-tools">
      <Button icon={<Plus size={15} />} disabled={steps.length >= 12} onClick={add}>添加步骤</Button>
      <Button icon={<Trash2 size={15} />} disabled={steps.length <= 2} onClick={remove}>移除步骤</Button>
    </div>
    <WorkflowGraph steps={steps} selected={selection} select={select} />
    {cyclic && <Alert type="error" showIcon message="存在循环依赖，请取消相关前置任务" />}
    <StepEditor scope={scope} steps={steps} current={current} change={change} />
    <div className="wf-tools">
      <Button disabled={busy} onClick={close}>取消</Button>
      <Button type="primary" icon={<Save size={15} />} aria-label="保存流程"
        disabled={disabled || cyclic || !draft.name.trim() || steps.some(step => !step.label.trim()
          || (step.task && (!validAlias.test(step.task.pool) || !validAlias.test(step.task.alias)))
          || (step.kind === 'asset_group' && (!step.asset_ids?.length || !step.group_name?.trim())))}
        onClick={() => submit(draft)}>保存流程</Button>
    </div>
  </section>;
}
