import { afterEach, expect, it, vi } from 'vitest';
import { apiFetch } from './client';
import { resetResources } from '../hooks/resourceStore';

afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

it('bounds conditional copies by decoded bytes even without a Content-Length header', async () => {
  const payload = { name: '台'.repeat(180_000) };
  const request = vi.fn(async (_url: string, _init: RequestInit) =>
    Response.json(payload, { headers: { ETag: '"large"' } }));
  vi.stubGlobal('fetch', request);
  const first = await apiFetch('/api/v1/assets');
  expect(await first.json()).toEqual(payload);
  await apiFetch('/api/v1/assets');
  expect(new Headers(request.mock.calls[1][1].headers).has('If-None-Match')).toBe(false);
});

it('only reuses a validated representation for the same query and identity', async () => {
  const request = vi.fn().mockImplementation(async (_url: string, init: RequestInit) =>
    new Headers(init.headers).has('If-None-Match')
      ? new Response(null, { status: 304 })
      : Response.json({ total: 7 }, { headers: { ETag: '"one"' } }));
  vi.stubGlobal('fetch', request);
  const get = async (page: number) => (await apiFetch(`/api/v1/events?page=${page}`)).json();
  await get(1);
  expect(await get(1)).toEqual({ total: 7 });
  await get(2);
  resetResources();
  await get(1);
  expect(request.mock.calls.map(([, init]) => new Headers(init.headers).get('If-None-Match')))
    .toEqual([null, '"one"', null, null]);
});

it('ignores a late 401 from a prior identity even if a transport ignores cancellation', async () => {
  const expire = vi.fn();
  window.addEventListener('sentinel:session-expired', expire);
  let finish!: (response: Response) => void;
  vi.stubGlobal('fetch', vi.fn(() => new Promise<Response>(done => { finish = done; })));
  const request = apiFetch('/api/v1/assets');
  resetResources();
  finish(new Response(null, { status: 401 }));
  await request;
  expect(expire).not.toHaveBeenCalled();
  window.removeEventListener('sentinel:session-expired', expire);
});

it('expires an active session after an unauthorized response', async () => {
  const expire = vi.fn();
  window.addEventListener('sentinel:session-expired', expire);
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ status: 401 }));
  await apiFetch('/api/v1/dashboard');
  expect(expire).toHaveBeenCalledOnce();
  window.removeEventListener('sentinel:session-expired', expire);
});

it('does not let an aborted old request expire a newly established session', async () => {
  const expire = vi.fn();
  window.addEventListener('sentinel:session-expired', expire);
  const controller = new AbortController();
  let resolve!: (response: { status: number }) => void;
  vi.stubGlobal('fetch', vi.fn().mockReturnValue(new Promise((done) => { resolve = done; })));
  const pending = apiFetch('/api/v1/dashboard', { signal: controller.signal });
  controller.abort();
  resolve({ status: 401 });
  await pending;
  expect(expire).not.toHaveBeenCalled();
  window.removeEventListener('sentinel:session-expired', expire);
});
