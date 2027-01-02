import { denyResource, invalidateResources, onResourceReset, resourceGeneration } from '../hooks/resourceStore';

const views: Record<string, string[]> = {
  assets: ['assets', 'cmdb', 'monitoring', 'events', 'observability', 'incidents', 'dashboard', 'findings'],
  'automation-workflows': ['automation-workflows', 'assets', 'cmdb', 'monitoring', 'events', 'observability',
    'incidents', 'dashboard', 'findings', 'operations'],
  events: ['events', 'monitoring', 'incidents', 'observability', 'dashboard'],
  alerts: ['events', 'monitoring', 'incidents', 'observability', 'dashboard'],
  monitoring: ['monitoring', 'events', 'observability', 'dashboard'],
  patches: ['patches', 'findings', 'observability', 'operations', 'monitoring', 'dashboard'],
  vulnerabilities: ['findings', 'patches', 'observability', 'monitoring', 'dashboard'],
  'alert-connectors': ['alert-connectors', 'operations', 'events', 'dashboard'],
  incidents: ['incidents', 'events', 'dashboard'],
  cmdb: ['cmdb', 'observability', 'assets', 'probes', 'dashboard'],
  probes: ['probes', 'observability', 'events', 'dashboard'],
  'scan-tasks': ['tasks', 'reports', 'dashboard', 'findings', 'observability', 'monitoring'],
  'diagnostic-grants': ['diagnostic-grants', 'events'],
};
const conditional = new Set(['dashboard', 'assets', 'events', 'monitoring/summary', 'incidents']);
interface Representation { tag: string; body: ArrayBuffer; until: number }
const maxBytes = 512_000;
const responses = new Map<string, Representation>();
onResourceReset(() => responses.clear());

// Content-Length may be absent or reflect a compressed transfer.
async function copyBody(response: Response): Promise<ArrayBuffer | undefined> {
  const reader = response.clone().body?.getReader();
  if (!reader) return;
  const chunks: Uint8Array[] = [];
  let size = 0;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > maxBytes) {
        // The original response still needs to be consumed by the caller.
        void reader.cancel().catch(error => console.warn('取消响应副本失败', error));
        return;
      }
      chunks.push(value);
    }
  } finally { reader.releaseLock(); }
  const copy = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) {
    copy.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return copy.buffer;
}

function resourcePath(url: string): string {
  return url.startsWith('/api/v1/') ? url.slice(8).split('?')[0] : '';
}

export function invalidateWrite(url: string): void {
  const path = resourcePath(url);
  const [domain, section] = path.split('/');
  if (!domain) return;
  if (domain === 'auth') {
    if (section === 'users' || section === 'access-policy') invalidateResources(['users', 'audit-log']);
    if (path === 'auth/me/mfa/reset') invalidateResources(['personal-security', 'audit-log']);
    // A successful confirmation revokes this session. A status read here would
    // race the response body containing the one-time recovery codes.
    if (path === 'auth/me/mfa/confirm') invalidateResources(['audit-log']);
    return;
  }
  if ((path.endsWith('/test') && ['system', 'agent', 'alert-notification-config'].includes(domain))
    || (domain === 'agent' && path.endsWith('/validate'))) {
    invalidateResources(['audit-log']);
    return;
  }
  const affected = views[domain] ?? [domain, 'dashboard'];
  invalidateResources([...affected, ...(affected.includes('events') ? ['alerts'] : []), 'audit-log']);
}

// Private, in-memory validators. Reuse requires a new authenticated 304 for the exact URL.
export async function validatedFetch(input: RequestInfo | URL, init: RequestInit): Promise<Response> {
  if (typeof input !== 'string' || (init.method ?? 'GET') !== 'GET'
    || !conditional.has(resourcePath(input))) return fetch(input, init);
  const scope = resourceGeneration();
  const previous = responses.get(input);
  const cached = previous && previous.until > Date.now() ? previous : undefined;
  const headers = new Headers(init.headers);
  if (cached) headers.set('If-None-Match', cached.tag);
  const response = await fetch(input, { ...init, cache: 'no-store', headers: cached ? headers : init.headers });
  const current = () => scope === resourceGeneration() && !init.signal?.aborted;
  if (!current()) return response;
  if (response.status === 304 && cached) {
    return new Response(cached.body, { headers: { 'Content-Type': 'application/json', ETag: cached.tag } });
  }
  if (response.status === 401 || response.status === 403) responses.clear();
  if (response.status === 403) {
    const domain = resourcePath(input).split('/')[0];
    denyResource(domain, Object.assign(new Error('无权读取此数据'), { status: 403 }));
  }
  const tag = response.headers?.get('ETag');
  if (!response.ok || !tag || Number(response.headers.get('Content-Length')) > maxBytes
    || !response.headers.get('Content-Type')?.includes('application/json')) return response;
  const body = await copyBody(response);
  if (current() && body) {
    responses.delete(input);
    responses.set(input, { tag, body, until: Date.now() + 60_000 });
    if (responses.size > 16) responses.delete(responses.keys().next().value!);
  }
  return response;
}
