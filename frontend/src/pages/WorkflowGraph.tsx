import { useId } from 'react';
import { Activity, FileCheck2, FolderTree, Server, UserCheck } from 'lucide-react';
import { kinds, states, type Step, type Run } from '../api/automation-workflows';

const icons = { health: Activity, manual: UserCheck, backup_receipt: FileCheck2, asset_group: FolderTree, distributed: Server };
const width = 176, height = 72, col = width + 56, row = height + 20;

export function layout(steps: Step[]) {
  const columns: Step[][] = [];
  const seen = new Set<string>();
  let cyclic = false;
  while (seen.size < steps.length) {
    const pending = steps.filter(step => !seen.has(step.id));
    const ready = pending.filter(step => step.depends_on.every(id => seen.has(id)));
    if (!ready.length) {
      cyclic = true;
      columns.push(...pending.map(step => [step]));
      break;
    }
    columns.push(ready);
    ready.forEach(step => seen.add(step.id));
  }
  const rows = Math.max(...columns.map(items => items.length));
  const nodes = columns.flatMap((items, i) => items.map((step, j) => ({
    step, x: i * col + 12, y: ((rows - items.length) / 2 + j) * row + 16,
  })));
  return { cyclic, nodes, w: columns.length * col - 32, h: rows * row + 12 };
}

interface GraphProps {
  steps: Step[]; run?: Run | null; selected?: string; select?: (id: string) => void;
}

export function WorkflowGraph({ steps, run, selected, select }: GraphProps) {
  const { nodes, w, h } = layout(steps);
  const marker = useId().replaceAll(':', '');
  return <div className="wf-graph" aria-label="任务依赖图" role="region">
    <div style={{ width: w, height: h }}>
      <svg width={w} height={h} aria-hidden>
        <defs><marker id={marker} markerWidth="6" markerHeight="6" refX="5" refY="3" orient="auto">
          <path d="M0,0 L6,3 L0,6 Z" fill="currentColor" />
        </marker></defs>
        {nodes.flatMap(({ step, x, y }) => step.depends_on.map(parent => {
          const from = nodes.find(node => node.step.id === parent);
          if (!from) return null;
          const start = from.x + width, top = from.y + height / 2, bottom = y + height / 2;
          const path = x - from.x === col
            ? `M${start} ${top} C${start + 32} ${top} ${x - 32} ${bottom} ${x - 3} ${bottom}`
            : `M${start} ${top} H${start + 9} V6 H${x - 10} V${bottom} H${x - 3}`;
          const failure = step.when === 'failure';
          return <path key={`${parent}-${step.id}`} data-edge={parent} d={path} stroke={failure ? '#bb531c' : 'currentColor'}
            strokeDasharray={failure ? '5 3' : undefined}
            strokeWidth="1.6" fill="none" markerEnd={`url(#${marker})`} />;
        }))}
      </svg>
      {nodes.map(({ step, x, y }) => {
        const Icon = icons[step.kind], index = steps.indexOf(step) + 1;
        const parents = step.depends_on.map(id => steps.find(item => item.id === id)?.label);
        const trigger = step.when === 'failure' ? '有失败' : '全部通过';
        const title = `${step.label} · ${kinds[step.kind]} · ${parents.length ? `${trigger}：${parents.join('、')}` : '无前置'}`;
        const content = <><span><Icon size={16} /><strong>{step.label || `步骤 ${index}`}</strong></span>
          <small>{index} · {step.when === 'failure' ? '失败分支 · ' : ''}{run ? states[run.states[step.id]] : kinds[step.kind]}</small></>;
        const props = { title, style: { left: x, top: y, width, height }, className: 'wf-node' };
        return select ? <button key={step.id} type="button" {...props} aria-label={`编辑步骤 ${index}`}
          aria-pressed={selected === step.id} onClick={() => select(step.id)}>{content}</button>
          : <div key={step.id} {...props} data-state={run?.states[step.id]}>{content}</div>;
      })}
    </div>
  </div>;
}
