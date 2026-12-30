import { fireEvent, render, screen } from '@testing-library/react';
import { ConfigProvider } from 'antd';
import { afterEach, expect, it, vi } from 'vitest';
import { ExternalAlertsTab } from '../components/events/ExternalAlertsTab';
import { AuditLogPage } from './AuditLogPage';
import { IncidentsPage } from './IncidentsPage';

afterEach(() => vi.unstubAllGlobals());

it.each(['audit-log', 'incidents', 'alerts'])('retains safe %s rows and retries the requested page', async domain => {
  const viewer = { role: 'operator' as const, permissions: [`${domain}:read`] };
  const request = vi.fn(async (url: string) => {
    const params = new URL(url, 'https://example.test').searchParams;
    const second = params.get('offset') === '20' || params.get('page') === '2';
    if (second && request.mock.calls.length === 2) return Response.json({ detail: '暂时不可用' }, { status: 503 });
    const title = second ? 'second-row' : 'first-row';
    const row = { id: title, title, status: 'open', severity: 'high', target: title, source: 'authentication',
      created_at: '2026-01-01T00:00:00Z', received_at: '2026-01-01T00:00:00Z' };
    return Response.json({ items: [row], total: 28 });
  });
  vi.stubGlobal('fetch', request);
  render(<ConfigProvider theme={{ token: { motion: false } }}>
    {domain === 'audit-log' ? <AuditLogPage /> : domain === 'incidents' ? <IncidentsPage currentUser={viewer} />
      : <ExternalAlertsTab currentUser={viewer} />}
  </ConfigProvider>);
  await screen.findByText('first-row');
  fireEvent.click(screen.getByTitle('2'));
  const retry = await screen.findByRole('button', { name: /重\s*试/ });
  expect(screen.getByText('first-row')).toBeVisible();
  expect(screen.getByTitle('1')).toHaveClass('ant-pagination-item-active');
  fireEvent.click(retry);
  expect(await screen.findByText('second-row')).toBeVisible();
  expect(screen.queryByText('first-row')).toBeNull();
  expect(screen.getByTitle('2')).toHaveClass('ant-pagination-item-active');
  expect(request.mock.calls[2][0]).toBe(request.mock.calls[1][0]);
});
