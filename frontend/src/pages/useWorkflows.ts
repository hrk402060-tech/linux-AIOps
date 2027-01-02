import { useEffect, useRef, useState } from 'react';
import { ApiError } from '../api/client';
import { getWorkflowData, submitWorkflow, workflowDomain,
  type Command, type Definition, type Listing, type Workflow } from '../api/automation-workflows';
import { denyResource, resourceGeneration, updateResource } from '../hooks/resourceStore';
import { usePageState, useResource } from '../hooks/useResource';

const policy = { volatile: true, staleMs: 0, maxAgeMs: 60_000 };
export const pageSize = 10;

function useSubmission() {
  const alive = useRef(false);
  const pending = useRef(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; };
  }, []);
  async function submit(request: () => Promise<Workflow>, done: (value: Workflow) => void, refresh: () => void) {
    if (pending.current) return;
    const generation = resourceGeneration();
    const current = () => alive.current && generation === resourceGeneration();
    pending.current = true;
    setBusy(true);
    setError('');
    try {
      const saved = await request();
      if (current()) done(saved);
    } catch (reason) {
      if (!current()) return;
      if (reason instanceof ApiError && [401, 403].includes(reason.status)) {
        denyResource(workflowDomain, reason);
      } else {
        setError(reason instanceof ApiError ? reason.message : '提交结果未知，请刷新核对');
        refresh();
      }
    } finally {
      pending.current = false;
      if (current()) setBusy(false);
    }
  }
  return { busy, error, submit, clear: () => setError('') };
}

export function useWorkflows(scope: string) {
  const [page, setPage] = usePageState(`wf-page:${scope}`, 1);
  const [selected, setSelected] = useState('');
  const [draft, edit] = useState<Definition | null | undefined>();
  const write = useSubmission();
  const list = useResource([workflowDomain, scope, 'list', page],
    signal => getWorkflowData<Listing>(`?offset=${(page - 1) * pageSize}&limit=${pageSize}`, signal), policy);
  const id = selected || list.data?.items[0]?.id || '';
  const key = [workflowDomain, scope, 'item', id];
  const detail = useResource(key, signal => getWorkflowData<Workflow>(`/${id}`, signal), {
    ...policy, enabled: !!id && draft === undefined,
    pollMs: value => value?.run?.status === 'waiting' && value.steps.some(step =>
      step.task?.auto_collect && value.run?.states[step.id] === 'ready') ? 5000 : 0,
  });
  const item = detail.data;
  const refresh = () => { void list.refresh(); void detail.refresh(); };
  const select = (next: string) => { write.clear(); edit(undefined); setSelected(next); };
  const save = (value: Definition) => write.submit(() => submitWorkflow('', value), saved => {
    setPage(1);
    select(saved.id);
  }, refresh);
  const send = (command: Command) => {
    if (!item) return;
    void write.submit(() => submitWorkflow(`/${item.id}/commands`, { ...command, version: item.version }), saved => {
      updateResource<Workflow>(key, prior => prior.version < saved.version ? saved : prior);
      select(saved.id);
      setPage(1);
    }, refresh);
  };
  const denied = [list.error, detail.error].some(reason => reason instanceof ApiError && [401, 403].includes(reason.status));
  useEffect(() => { if (denied) edit(undefined); }, [denied]);
  return { list, detail, page, id, draft, item, write, denied, refresh, edit, select, save, send,
    paginate: (next: number) => { setPage(next); select(''); } };
}
