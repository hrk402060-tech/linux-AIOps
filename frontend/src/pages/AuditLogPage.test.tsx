import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import { ConfigProvider } from 'antd';
import { afterEach, expect, it, vi } from 'vitest';
import { AuditLogPage } from './AuditLogPage';
import { usePageState } from '../hooks/useResource';
import { applyPlatformPreferences, defaultPlatformPreferences } from '../utils/platformPreferences';

afterEach(() => vi.unstubAllGlobals());

it('submits the operator and exact action together from either field and resets pagination', async () => {
  const request = vi.fn(async (url: string) => {
    const params = new URL(url, 'http://example.test').searchParams;
    const target = `${params.get('operator')}:${params.get('action')}:${params.get('page')}`;
    return Response.json({ total: 44, items: [{ id: target, target, source: 'report' }] });
  });
  vi.stubGlobal('fetch', request);
  render(<AuditLogPage />);
  fireEvent.click(await screen.findByTitle('2'));
  await screen.findByText('null:null:2');
  const operator = screen.getByLabelText('审计操作人');
  const action = screen.getByLabelText('审计动作');
  fireEvent.change(operator, { target: { value: ' alice ' } });
  fireEvent.change(action, { target: { value: ' downloaded ' } });
  expect(request).toHaveBeenCalledTimes(2);
  fireEvent.keyDown(action, { key: 'Enter', code: 'Enter', keyCode: 13 });
  await waitFor(() => expect(request).toHaveBeenCalledTimes(3));
  expect(new URL(request.mock.calls.at(-1)![0], 'http://example.test').searchParams.get('operator')).toBe('alice');
  await screen.findByText('alice:downloaded:1');
  fireEvent.change(operator, { target: { value: 'bob' } });
  fireEvent.change(action, { target: { value: '' } });
  fireEvent.keyDown(operator, { key: 'Enter', code: 'Enter', keyCode: 13 });
  await screen.findByText('bob:null:1');
  expect(request).toHaveBeenCalledTimes(4);
});

it('keeps pending search terms separate from confirmed rows when returning and refreshing', async () => {
  const request = vi.fn(async (url: string) => {
    const target = new URL(url, 'http://example.test').searchParams.get('action') ?? 'original';
    return Response.json({ total: 1, items: [{ id: target, target, source: 'report' }] });
  });
  vi.stubGlobal('fetch', request);
  const first = render(<AuditLogPage />);
  await screen.findByText('original');
  fireEvent.change(screen.getByLabelText('审计动作'), { target: { value: 'changed' } });
  first.unmount();
  render(<AuditLogPage />);
  expect(screen.getByLabelText('审计动作')).toHaveValue('changed');
  expect(screen.getByText('original')).toBeVisible();
  fireEvent.click(screen.getByLabelText('刷新审计日志'));
  await waitFor(() => expect(request).toHaveBeenCalledTimes(2));
  expect(request.mock.calls[1][0]).toEqual(request.mock.calls[0][0]);
  fireEvent.click(screen.getByRole('button', { name: '查询审计日志' }));
  expect(await screen.findByText('changed')).toBeVisible();
  expect(request).toHaveBeenCalledTimes(3);
});
it('marks an undated legacy entry without presenting a made-up local time', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({ total: 1, items: [{
    id: 'old', source: 'report', action: 'created', occurred_at: '0001-01-01T00:00:00+00:00',
  }] })));
  render(<AuditLogPage />);
  expect(await screen.findByText('时间未知')).toBeInTheDocument();
});

it('restores calendar dates, recomputes their UTC range on a platform timezone change and clears both bounds', async () => {
  const fetchMock = vi.fn(async (_url: string) => Response.json({ total: 1, items: [{
    id: 'key:1', source: 'ssh_host_key', action: 'confirmed', operator: 'alice', target: 'host', detail: '已确认',
    occurred_at: '2026-12-21T16:15:00Z',
  }] }));
  vi.stubGlobal('fetch', fetchMock);
  const params = () => new URL(fetchMock.mock.calls.at(-1)![0], 'http://example.test').searchParams;
  renderHook(() => usePageState('audit-log:filters', { since: '2026-12-22', until: '2026-12-22' })).unmount();
  const view = render(<AuditLogPage />);
  try {
    await screen.findByText('alice');
    expect(params().get('since')).toBe('2026-12-21T16:00:00.000Z');
    expect(params().get('until')).toBe('2026-12-22T15:59:59.999999Z');
    expect(screen.getByText('SSH 主机密钥')).toBeInTheDocument();
    expect(screen.getByText(/2026\/12\/22 00:15:00/)).toBeInTheDocument();
    act(() => applyPlatformPreferences({ ...defaultPlatformPreferences, timezone: 'UTC' }));
    await waitFor(() => expect(params().get('since')).toBe('2026-12-22T00:00:00.000Z'));
    expect(params().get('until')).toBe('2026-12-22T23:59:59.999999Z');
    await screen.findByText(/2026\/12\/21 16:15:00/);
    expect(screen.getAllByDisplayValue('2026-12-22')).toHaveLength(2);
    fireEvent.click(view.container.querySelector('.ant-picker-clear')!);
    await waitFor(() => expect(params().has('since')).toBe(false));
    expect(params().has('until')).toBe(false);
    expect(fetchMock).toHaveBeenCalledTimes(3);
  } finally {
    view.unmount();
    applyPlatformPreferences(defaultPlatformPreferences);
  }
});
it('restores the confirmed audit query and rows without confusing a late response from a different query', async () => {
  const request = vi.fn().mockReturnValueOnce(new Promise(() => undefined)).mockResolvedValueOnce({
    ok: true, json: async () => ({ total: 1, items: [{ id: 'audit-1', action: '确认维护', operator: 'alice',
      source: 'event_disposition', target: 'issue', detail: '已复核', occurred_at: '2026-10-03T01:00:00Z' }] }),
  });
  vi.stubGlobal('fetch', request);
  const first = render(<AuditLogPage />);
  const operator = screen.getByLabelText('审计操作人');
  fireEvent.change(operator, { target: { value: 'alice' } });
  fireEvent.keyDown(operator, { key: 'Enter', code: 'Enter', keyCode: 13 });
  await screen.findByText('确认维护');
  first.unmount();
  render(<AuditLogPage />);
  expect(screen.getByLabelText('审计操作人')).toHaveValue('alice');
  expect(screen.getByText('确认维护')).toBeVisible();
  expect(request).toHaveBeenCalledTimes(2);
});
it('filters cluster audits using the Kubernetes source', async () => {
  const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ total: 0, items: [] }) });
  vi.stubGlobal('fetch', fetchMock);
  render(<ConfigProvider><AuditLogPage /></ConfigProvider>);
  await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
  fireEvent.mouseDown(screen.getByRole('combobox', { name: '审计来源' }));
  fireEvent.click(await screen.findByText('Kubernetes 集群', { selector: '.ant-select-item-option-content' }));
  await waitFor(() => expect(fetchMock).toHaveBeenLastCalledWith(
    '/api/v1/audit-log?source=kubernetes_cluster&page=1&page_size=20', expect.anything(),
  ));
});
it('shows and filters administrator notification audits using their backend source', async () => {
  const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ total: 1, items: [{ id: 'notification:1', source: 'alert_notification', action: 'notification_acknowledged', operator: 'ops-admin', detail: 'human acknowledgment', target: 'notice-1', occurred_at: '2026-10-03T01:00:00Z' }] }) });
  vi.stubGlobal('fetch', fetchMock);
  render(<ConfigProvider><AuditLogPage /></ConfigProvider>);
  expect(await screen.findByText('告警通知')).toBeInTheDocument();
  expect(screen.queryByText('alert_notification')).not.toBeInTheDocument();
  fireEvent.mouseDown(screen.getByRole('combobox', { name: '审计来源' }));
  fireEvent.click(await screen.findByText('告警通知', { selector: '.ant-select-item-option-content' }));
  await waitFor(() => expect(fetchMock).toHaveBeenLastCalledWith(
    '/api/v1/audit-log?source=alert_notification&page=1&page_size=20', expect.anything(),
  ));
});
it('filters provider configuration audits using the exact backend source', async () => {
  const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ total: 0, items: [] }) });
  vi.stubGlobal('fetch', fetchMock);
  render(<ConfigProvider><AuditLogPage /></ConfigProvider>);
  await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
  fireEvent.mouseDown(screen.getByRole('combobox', { name: '审计来源' }));
  fireEvent.click(await screen.findByText('AI 模型配置'));
  await waitFor(() => expect(fetchMock).toHaveBeenLastCalledWith(
    '/api/v1/audit-log?source=ai_provider_config&page=1&page_size=20', expect.anything(),
  ));
});
it('shows normalized audit metadata without terminal content', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({ total: 1, items: [{ id: 'asset:1', source: 'asset_lifecycle', action: 'disabled', operator: 'security-admin', detail: 'planned maintenance', target: 'node-1', occurred_at: '2026-09-09T00:00:00Z' }] }) }));
  render(<ConfigProvider><AuditLogPage /></ConfigProvider>);
  expect(await screen.findByText('security-admin')).toBeInTheDocument();
  expect(screen.getByText('资产生命周期')).toBeInTheDocument();
  expect(screen.queryByText('terminal input')).not.toBeInTheDocument();
});
