import { afterEach, expect, it, vi } from 'vitest';
import { renderHook } from '@testing-library/react';
import { warmPage } from './navigationData';
import { readResource, resetResources } from './resourceStore';
import { usePageState } from './useResource';
import type { AuthUser } from '../api/auth';

const user = { role: 'operator', enabled: true, permissions: ['assets:read'] } as AuthUser;
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

it('only warms authorized reads and skips offline connections, credentials and terminal', async () => {
  const http = vi.fn().mockResolvedValue(Response.json([{ id: 1 }]));
  vi.stubGlobal('fetch', http);
  await warmPage('dashboard', user);
  await warmPage('credentials', { ...user, role: 'admin' });
  await warmPage('terminal', { ...user, role: 'admin' });
  const network = vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false);
  await warmPage('assets', user);
  expect(http).not.toHaveBeenCalled();
  network.mockReturnValue(true);
  await warmPage('assets', user);
  await warmPage('assets', user);
  expect(http).toHaveBeenCalledOnce();
  expect(readResource(['assets', 'active'])).toEqual([{ id: 1 }]);
});

it('uses only one prefetch slot per page and respects the restored query', async () => {
  renderHook(() => usePageState('assets:list', { lifecycle: 'disabled' })).unmount();
  renderHook(() => usePageState('cmdb:lifecycle', 'archived')).unmount();
  const replies: Array<() => void> = [];
  const http = vi.fn((_url: string) => new Promise<Response>(resolve => {
    replies.push(() => resolve(Response.json([])));
  }));
  vi.stubGlobal('fetch', http);
  const admin = { ...user, role: 'admin' as const };
  const tasks = ['assets', 'assets', 'cmdb', 'dashboard'].map(page => warmPage(page as 'assets' | 'cmdb' | 'dashboard', admin));
  const requests = http.mock.calls.map(([url]) => url);
  replies.forEach(reply => reply());
  await Promise.all(tasks);
  expect(requests).toEqual(['/api/v1/assets?lifecycle=disabled', '/api/v1/cmdb/tree?lifecycle=archived']);
  expect(readResource(['assets', 'disabled'])).toEqual([]);
});

it('matches filtered service and event reads and skips hidden event tabs', async () => {
  const http = vi.fn(async (_url: string) => Response.json({}));
  vi.stubGlobal('fetch', http);
  const admin = { ...user, role: 'admin' as const };
  renderHook(() => usePageState('observability:query', 'web')).unmount();
  renderHook(() => usePageState('observability:status', 'down')).unmount();
  renderHook(() => usePageState('events:filters', { severity: 'high' })).unmount();
  renderHook(() => usePageState('events:page', 3)).unmount();
  await warmPage('observability', admin);
  await warmPage('alerts', admin);
  renderHook(() => usePageState('events:tab', 'external')).unmount();
  await warmPage('alerts', admin);
  expect(http.mock.calls.map(([url]) => url)).toEqual([
    '/api/v1/observability/services?query=web&status=down', '/api/v1/events?severity=high&page=3&page_size=20',
  ]);
});

it('warms only the operations section of the dashboard', async () => {
  const http = vi.fn(async (_url: string) => Response.json({ active_alerts: 3 }));
  vi.stubGlobal('fetch', http);
  await warmPage('dashboard', { ...user, permissions: ['dashboard:read'] });
  expect(http.mock.calls.map(([url]) => url)).toEqual(['/api/v1/dashboard?section=operations']);
  expect(readResource(['dashboard', 'operations'])).toEqual({ active_alerts: 3 });
  expect(readResource(['dashboard'])).toBeUndefined();
});

it('warms the last applied incident filters and page, ignoring unsubmitted searches', async () => {
  const data = { items: [{ id: 'i1' }], total: 53 };
  const http = vi.fn(async (_url: string) => Response.json(data));
  vi.stubGlobal('fetch', http);
  renderHook(() => usePageState('incidents:filters', { query: 'app', severity: 'high', status: 'open' })).unmount();
  renderHook(() => usePageState('incidents:query', 'unfinished draft')).unmount();
  renderHook(() => usePageState('incidents:page', { requested: 3, displayed: 3 })).unmount();
  await warmPage('incidents', user);
  expect(http).not.toHaveBeenCalled();
  const reader = { ...user, permissions: ['incidents:read'] };
  await Promise.all([warmPage('incidents', reader), warmPage('incidents', reader)]);
  await warmPage('incidents', reader);
  expect(http.mock.calls.map(([url]) => url)).toEqual([
    '/api/v1/incidents?query=app&severity=high&status=open&offset=40&limit=20',
  ]);
  expect(readResource(['incidents', 'app', 'high', 'open', 3])).toEqual(data);
});

it('warms only visible fields for the last probe service and page, never policy or run evidence', async () => {
  const http = vi.fn(async (_url: string) => Response.json({
    total: 12, items: [{ id: 'p1', status: 'active', current_status: 'stale', latest_run: {
      status: 'healthy', checked_at: '2026-11-08T04:08:00Z', trace_id: 'private-trace',
      config_snapshot: { url: 'private-url' }, operator_username: 'private-name',
    } }],
  }));
  vi.stubGlobal('fetch', http);
  renderHook(() => usePageState('probes:filter', 'service-2')).unmount();
  renderHook(() => usePageState('probes:page', 2)).unmount();
  await warmPage('probes', user);
  expect(http).not.toHaveBeenCalled();
  const reader = { ...user, permissions: ['probes:read'] };
  await warmPage('probes', reader);
  await warmPage('probes', reader);
  expect(http.mock.calls.map(([url]) => url)).toEqual(['/api/v1/probes?offset=10&limit=10&service_id=service-2']);
  expect(readResource(['probes', 'list', 'service-2', 2])).toEqual({
    total: 12, items: [{ id: 'p1', enabled: true, current_status: 'stale',
      latest_result: { status: 'healthy', checked_at: '2026-11-08T04:08:00Z' } }],
  });
});

it('cancels both list preloads on identity reset and discards late results', async () => {
  const replies: Array<() => void> = [];
  const http = vi.fn((_url: string, _options: RequestInit) => new Promise<Response>(resolve => {
    replies.push(() => resolve(Response.json({ total: 0, items: [] })));
  }));
  vi.stubGlobal('fetch', http);
  const reader = { ...user, permissions: ['incidents:read', 'probes:read'] };
  const tasks = [warmPage('incidents', reader), warmPage('probes', reader)];
  resetResources();
  replies.forEach(reply => reply());
  await Promise.all(tasks);
  expect(http.mock.calls.map(([, options]) => options.signal?.aborted)).toEqual([true, true]);
  expect(readResource(['incidents', '', '', '', 1])).toBeUndefined();
  expect(readResource(['probes', 'list', null, 1])).toBeUndefined();
});
