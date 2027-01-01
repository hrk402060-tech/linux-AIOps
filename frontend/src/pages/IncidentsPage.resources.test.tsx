import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { ConfigProvider } from 'antd';
import { afterEach, expect, it, vi } from 'vitest';
import type { Incident } from '../api/incidents';
import { IncidentDetailDrawer } from '../components/IncidentDetailDrawer';
import { IncidentsPage } from './IncidentsPage';

const admin = { role: 'admin' as const };
const first: Incident = {
  id: 'a', title: 'Alpha', status: 'open', severity: 'high', description: '原始描述',
  asset_id: 'node-a', asset_name: '主机 A', operator: 'admin', alert_id: null,
  task_id: null, created_at: '2026-01-01T00:00:00Z',
};
const second = { ...first, id: 'b', title: 'Beta', asset_id: 'node-b' };
const entry = (id: string, note: string) => ({
  incident_id: id, status: 'open', note, operator: 'admin', created_at: first.created_at,
});
function pending() {
  let resolve!: (value: Response) => void;
  const promise = new Promise<Response>(done => { resolve = done; });
  return { promise, send: (body: unknown, status = 200) => act(async () => {
    resolve(Response.json(body, { status }));
  }) };
}

function mountList() {
  const slow = pending();
  const fetcher = vi.fn(async (url: string, _init: RequestInit) => {
    if (url.endsWith('/a/timeline')) return slow.promise;
    if (url.endsWith('/b/timeline')) return Response.json([entry('b', 'Note B')]);
    return Response.json({ items: [first, second], total: 2 });
  });
  vi.stubGlobal('fetch', fetcher);
  render(<ConfigProvider theme={{ token: { motion: false } }}><IncidentsPage currentUser={admin} /></ConfigProvider>);
  return { slow, fetcher };
}

afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });

function draftView(item: Incident, write = true) {
  return <ConfigProvider theme={{ token: { motion: false } }}>
    <IncidentDetailDrawer incident={item} currentUser={{ role: 'operator',
      permissions: write ? ['incidents:read', 'incidents:write'] : ['incidents:read'] }} onClose={vi.fn()} />
  </ConfigProvider>;
}

function fillDraft() {
  fireEvent.click(screen.getByText('新建工单'));
  fireEvent.change(screen.getByLabelText('工单标题'), { target: { value: '测试工单' } });
  fireEvent.change(screen.getByLabelText('处理要求'), { target: { value: '保留处理要求' } });
  fireEvent.change(screen.getByLabelText(/SLA 到期时间/), { target: { value: '2030-01-02T03:04' } });
}

it('keeps the draft but blocks submit during a slow renewal, expiry, failure and retry', async () => {
  vi.useFakeTimers();
  const slow = pending();
  let reads = 0;
  const fetcher = vi.fn(async (url: string, init: RequestInit) => {
    if (url.endsWith('/timeline')) return Response.json([]);
    if (init.method === 'POST') return Response.json({}, { status: 201 });
    if (++reads === 2) return slow.promise;
    return Response.json(first);
  });
  vi.stubGlobal('fetch', fetcher);
  render(draftView(first));
  await act(async () => vi.advanceTimersByTimeAsync(0));
  fillDraft();
  const confirm = () => screen.getByText('创建工单').closest('button');
  await act(async () => vi.advanceTimersByTimeAsync(55_000));
  expect(confirm()).toBeDisabled();
  await act(async () => vi.advanceTimersByTimeAsync(6_000));
  expect(screen.getByLabelText('工单标题')).toHaveValue('测试工单');
  expect(screen.getByLabelText('处理要求')).toHaveValue('保留处理要求');
  expect(screen.getByLabelText(/SLA 到期时间/)).toHaveValue('2030-01-02T03:04');
  expect(confirm()).toBeDisabled();
  await slow.send({}, 503);
  expect(confirm()).toBeDisabled();
  const dialog = within(screen.getByLabelText('工单标题').closest<HTMLElement>('[role="dialog"]')!);
  fireEvent.click(dialog.getByRole('button', { name: /重\s*试/ }));
  await act(async () => vi.advanceTimersByTimeAsync(0));
  expect(confirm()).toBeEnabled();
  expect(screen.getByLabelText('工单标题')).toHaveValue('测试工单');
  expect(fetcher.mock.calls.filter(([, init]) => init.method === 'POST')).toHaveLength(0);
  fireEvent.click(confirm()!);
  await act(async () => vi.advanceTimersByTimeAsync(0));
  const posts = fetcher.mock.calls.filter(([, init]) => init.method === 'POST');
  expect(posts).toHaveLength(1);
  expect(posts[0][0]).toBe('/api/v1/incidents/a/tickets');
  expect(JSON.parse(String(posts[0][1].body))).toMatchObject({ title: '测试工单', description: '保留处理要求' });
});

it.each(['cancel', 'switch', 'read-only', 'denied', 'removed'])('drops the ticket draft after %s', async mode => {
  let status = 200;
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url.endsWith('/timeline')) return Response.json([]);
    return Response.json(url.endsWith('/a') ? first : second, { status });
  }));
  const view = render(draftView(first));
  await screen.findByText('新建工单');
  fillDraft();
  if (mode === 'cancel') fireEvent.click(screen.getByRole('button', { name: /取\s*消|cancel/i }));
  else if (mode === 'switch') view.rerender(draftView(second));
  else if (mode === 'read-only') view.rerender(draftView(first, false));
  else {
    status = mode === 'removed' ? 404 : 403;
    fireEvent.click(screen.getByLabelText('刷新故障详情'));
    await screen.findByText('故障详情读取失败');
    status = 200;
    fireEvent.click(screen.getByLabelText('刷新故障详情'));
  }
  expect(screen.queryByLabelText('工单标题')).toBeNull();
  view.rerender(draftView(first));
  fireEvent.click(await screen.findByText('新建工单'));
  expect(screen.getByLabelText('工单标题')).toHaveValue('');
  expect(screen.getByLabelText('处理要求')).toHaveValue('');
});

it('opens the requested timeline immediately and merges repeated clicks until it resolves', async () => {
  const { slow, fetcher } = mountList();
  const button = await screen.findByLabelText('查看 Alpha 时间线');
  fireEvent.click(button);
  fireEvent.click(button);
  expect(fetcher.mock.calls.filter(([url]) => url.endsWith('/a/timeline'))).toHaveLength(1);
  const panel = screen.getByRole('dialog', { name: 'Alpha · 不可变时间线' });
  expect(panel).not.toHaveTextContent('暂无');
  await slow.send([entry('a', 'Note A')]);
  expect(panel).toHaveTextContent('Note A');
});

it.each([false, true])('never applies a late A response to B or reopens a closed panel (closed=%s)', async closed => {
  const { slow, fetcher } = mountList();
  const a = await screen.findByLabelText('查看 Alpha 时间线');
  const b = screen.getByLabelText('查看 Beta 时间线');
  fireEvent.click(a);
  fireEvent.click(b);
  await screen.findByText('Note B');
  const panel = screen.getByRole('dialog', { name: 'Beta · 不可变时间线' });
  if (closed) fireEvent.click(within(panel).getByRole('button'));
  await slow.send([entry('a', 'Note A')]);
  expect(screen.queryByText('Note A')).not.toBeInTheDocument();
  expect(fetcher.mock.calls.find(([url]) => url.endsWith('/a/timeline'))?.[1].signal?.aborted).toBe(true);
  if (closed) expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  else expect(panel).toHaveTextContent('Note B');
});

it('rejects timeline rows from another incident and retries only the active target', async () => {
  const { slow, fetcher } = mountList();
  fireEvent.click(await screen.findByLabelText('查看 Alpha 时间线'));
  await slow.send([entry('b', 'Note B')]);
  expect(screen.queryByText('Note B')).not.toBeInTheDocument();
  fetcher.mockResolvedValueOnce(Response.json([entry('a', '属于 A')]));
  fireEvent.click(await screen.findByRole('button', { name: /重\s*试/ }));
  await screen.findByText('属于 A');
  expect(fetcher.mock.calls.at(-1)?.[0]).toBe('/api/v1/incidents/a/timeline');
});

it('retains independently loaded details and tickets through a delayed, failed and retried timeline', async () => {
  const slow = pending();
  let attempts = 0;
  let details = 0;
  const fetcher = vi.fn(async (url: string) => {
    if (url.endsWith('/timeline')) {
      attempts++;
      if (attempts === 2) return slow.promise;
      return Response.json([entry('a', attempts === 1 ? '旧时间线' : '新时间线')]);
    }
    if (url.endsWith('/tickets')) return Response.json([
      { id: 't1', incident_id: 'a', status: 'open', priority: 'high', title: '已有工单' },
    ]);
    return Response.json({ ...first, description: ++details === 1 ? '原始描述' : '最新描述' });
  });
  vi.stubGlobal('fetch', fetcher);
  render(<IncidentDetailDrawer incident={first} currentUser={admin} onClose={vi.fn()} />);
  await screen.findByText('旧时间线');
  fireEvent.click(screen.getByRole('button', { name: '加载工单' }));
  await screen.findByText('已有工单');
  fireEvent.click(screen.getByLabelText('刷新故障详情'));
  expect(screen.getByText('原始描述')).toBeInTheDocument();
  await screen.findByText('最新描述');
  expect(screen.getByText('旧时间线')).toBeInTheDocument();
  await slow.send({ detail: 'private-error' }, 503);
  const timeline = within(screen.getByRole('region', { name: '处置时间线' }));
  expect(timeline.getByText('旧时间线')).toBeInTheDocument();
  expect(timeline.getByText(/上次成功读取/)).toBeInTheDocument();
  expect(screen.queryByText('private-error')).not.toBeInTheDocument();
  expect(screen.getByText('最新描述')).toBeInTheDocument();
  expect(screen.getByText('已有工单')).toBeInTheDocument();
  const before = fetcher.mock.calls.length;
  fireEvent.click(timeline.getByRole('button', { name: /重\s*试/ }));
  await screen.findByText('新时间线');
  expect(fetcher.mock.calls).toHaveLength(before + 1);
  expect(details).toBe(2);
});

it('does not request a linked alert or enable ticket writes for incident-only readers', async () => {
  const linked = { ...first, alert_id: 'alert:x' };
  const fetcher = vi.fn(async (url: string) => Response.json(url.endsWith('/timeline') ? [] : linked));
  vi.stubGlobal('fetch', fetcher);
  render(<IncidentDetailDrawer incident={linked} currentUser={{ role: 'operator', permissions: ['incidents:read'] }}
    onClose={vi.fn()} />);
  await screen.findByText('原始描述');
  expect(fetcher.mock.calls.some(([url]) => url.startsWith('/api/v1/alerts/'))).toBe(false);
  expect(screen.queryByText('新建工单')).not.toBeInTheDocument();
});

it('clears the selected incident and does not expose a raw timeline denial to the list', async () => {
  const { slow } = mountList();
  fireEvent.click(await screen.findByLabelText('查看 Alpha 时间线'));
  await slow.send({ detail: 'private-error' }, 403);
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  expect(document.body).not.toHaveTextContent('Alpha');
  expect(document.body).not.toHaveTextContent('private-error');
  expect(document.body).toHaveTextContent('故障列表读取失败');
});

it('does not restore stale history while retrying a removed incident', async () => {
  const slow = pending();
  let details = 0;
  let history = 0;
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url.endsWith('/timeline')) return Response.json([entry('a', `记录 ${++history}`)]);
    if (++details === 2) return Response.json({}, { status: 404 });
    return details === 3 ? slow.promise : Response.json(first);
  }));
  render(<IncidentDetailDrawer incident={first} currentUser={admin} onClose={vi.fn()} />);
  await screen.findByText('记录 1');
  await screen.findByText('原始描述');
  fireEvent.click(screen.getByLabelText('刷新故障详情'));
  await screen.findByText(/该故障已不存在或不可访问/);
  expect(screen.queryByText(/^记录 /)).not.toBeInTheDocument();
  fireEvent.click(await screen.findByRole('button', { name: /重\s*试/ }));
  expect(screen.queryByText(/^记录 /)).not.toBeInTheDocument();
  await slow.send(first);
  expect(await screen.findByText('记录 3')).toBeVisible();
});
