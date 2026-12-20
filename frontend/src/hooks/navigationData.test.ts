import { afterEach, expect, it, vi } from 'vitest';
import { renderHook } from '@testing-library/react';
import { warmPage } from './navigationData';
import { readResource } from './resourceStore';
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
