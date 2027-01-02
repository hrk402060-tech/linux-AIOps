import { fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import type { Workflow } from '../api/automation-workflows';
import { WorkflowRun } from './WorkflowRun';
import { WorkflowEditor } from './WorkflowEditor';

const item: Workflow = {
  id: 'plan', name: '验收', version: 2,
  steps: [{ id: 'app', label: '订单', kind: 'distributed', depends_on: [],
    task: { kind: 'business', pool: 'east', alias: 'orders' } },
  { id: 'finish', label: '复核', kind: 'manual', depends_on: ['app'] }],
  run: { number: 1, started_by: 'admin', started_at: '2027-01-02T00:00:00Z', events: [], status: 'waiting',
    states: { app: 'ready', finish: 'blocked' }, jobs: { app: 'receipt-1' }, stopped_by: null, stopped_at: null },
};

it('only collects the receipt for this run without manual success', () => {
  const send = vi.fn();
  render(<WorkflowRun item={item} scope="qa" send={send} disabled={false} duplicate={vi.fn()} />);
  expect(screen.getByText(/receipt-1/)).toBeInTheDocument();
  expect(screen.queryByText('核验通过')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: '核对节点回执' }));
  expect(send).toHaveBeenCalledWith({ action: 'collect', step_id: 'app' });
});

it('allows explicitly switching a manual definition to automatic receipt checking', () => {
  const save = vi.fn();
  render(<WorkflowEditor source={item} scope="qa" submit={save} close={vi.fn()} disabled={false} busy={false} />);
  const option = screen.getByRole('checkbox', { name: '自动核对节点回执' });
  expect(option).not.toBeChecked();
  fireEvent.click(option);
  fireEvent.click(screen.getByRole('button', { name: '保存流程' }));
  expect(save.mock.calls[0][0].steps[0].task.auto_collect).toBe(true);
});

it('only saves an explicitly named business alias', () => {
  const save = vi.fn();
  render(<WorkflowEditor source={item} scope="qa" submit={save} close={vi.fn()} disabled={false} busy={false} />);
  const input = screen.getByLabelText('业务别名');
  const submit = screen.getByRole('button', { name: '保存流程' });
  fireEvent.change(input, { target: { value: '/arbitrary' } });
  expect(submit).toBeDisabled();
  fireEvent.change(input, { target: { value: 'orders-v2' } });
  fireEvent.click(submit);
  expect(save.mock.calls[0][0].steps[0].task).toEqual({ kind: 'business', alias: 'orders-v2', pool: 'east' });
});
