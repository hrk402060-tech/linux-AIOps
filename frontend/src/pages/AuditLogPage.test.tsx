import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { ConfigProvider } from 'antd';
import { afterEach, expect, it, vi } from 'vitest';
import { AuditLogPage } from './AuditLogPage';

afterEach(() => vi.unstubAllGlobals());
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
