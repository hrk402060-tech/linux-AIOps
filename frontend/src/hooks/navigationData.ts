import { useLayoutEffect } from 'react';
import type { PageKey } from '../App';
import type { AuthUser } from '../api/auth';
import {
  assetListKey, assetListResourceKey, getAssetsPage, normalizeAssetListFilters, type AssetListFilters,
} from '../api/assets';
import { getCmdbTree } from '../api/cmdb';
import { getDashboardSection } from '../api/dashboard';
import { eventRequest } from '../api/events';
import { getIncidents } from '../api/incidents';
import { getFleet } from '../api/monitoring';
import { getServiceObservability } from '../api/observability';
import { probeListSummary } from '../api/probeList';
import { getProbes } from '../api/probes';
import { canAccessPage, isPolicyManaged } from '../utils/pageAccess';
import { platformDateFilters } from '../utils/platformDateFilters';
import { keyOf, onResourceReset, prefetchResource, resourceGeneration } from './resourceStore';
import { readPageState } from './useResource';

const positions = new Map<PageKey, number>();
const warming = new Map<PageKey, Promise<void>>();
onResourceReset(() => { positions.clear(); warming.clear(); });
const loaders: Partial<Record<PageKey, () => Promise<void>>> = {
  dashboard: () => prefetchResource(['dashboard', 'operations'],
    signal => getDashboardSection('operations', signal), { maxAgeMs: 60_000 }),
  assets: () => {
    const filters = normalizeAssetListFilters(readPageState<Partial<AssetListFilters>>('assets:list'));
    const stored = readPageState<{ scope?: string; requested?: number }>('assets:page');
    const page = Math.max(1, stored?.scope === keyOf([assetListKey(filters), true]) ? stored.requested ?? 1 : 1);
    return prefetchResource(assetListResourceKey(filters, page), signal => getAssetsPage(filters, page, signal),
      { maxAgeMs: 60_000 });
  },
  cmdb: () => {
    const lifecycle = readPageState<Parameters<typeof getCmdbTree>[0]>('cmdb:lifecycle') ?? 'active';
    return prefetchResource(['cmdb', lifecycle], signal => getCmdbTree(lifecycle, '', signal));
  },
  'server-monitoring': () => prefetchResource(['monitoring', 'fleet'], getFleet, { staleMs: 10_000, maxAgeMs: 120_000 }),
  observability: () => {
    const query = readPageState<string>('observability:query') ?? '';
    const status = readPageState<string>('observability:status');
    return prefetchResource(['observability', query, status ?? '', ''],
      signal => getServiceObservability({ query, status }, signal), { staleMs: 10_000 });
  },
  probes: () => {
    const filter = readPageState<string>('probes:filter');
    const page = readPageState<number>('probes:page') ?? 1;
    return prefetchResource(['probes', 'list', filter ?? null, page],
      signal => getProbes(filter, page, signal).then(probeListSummary), { staleMs: 10_000, maxAgeMs: 60_000 });
  },
  incidents: () => {
    const filters = readPageState<Record<string, string>>('incidents:filters') ?? {};
    const page = readPageState<{ requested: number }>('incidents:page')?.requested ?? 1;
    return prefetchResource(['incidents', filters.query ?? '', filters.severity ?? '', filters.status ?? '', page],
      signal => getIncidents({ ...filters, offset: String((page - 1) * 20), limit: '20' }, signal));
  },
  alerts: () => {
    if ((readPageState<string>('events:tab') ?? 'activity') !== 'activity') return Promise.resolve();
    const filters = platformDateFilters(readPageState<Record<string, string>>('events:filters') ?? {});
    const query = { ...filters, page: String(readPageState<number>('events:page') ?? 1), page_size: '20' };
    return prefetchResource(['events', query],
      signal => eventRequest(`/api/v1/events?${new URLSearchParams(query)}`, undefined, 'GET', signal),
      { staleMs: 10_000, maxAgeMs: 60_000 });
  },
};

export async function warmPage(page: PageKey, user: AuthUser): Promise<void> {
  const connection = (navigator as Navigator & { connection?: { saveData?: boolean; effectiveType?: string } }).connection;
  const load = loaders[page];
  if (!load || !user.enabled || user.must_change_password || !canAccessPage(user, page)
    || (page === 'alerts' && isPolicyManaged(user)) || !navigator.onLine || document.hidden
    || connection?.saveData || connection?.effectiveType?.includes('2g')) return;
  const current = warming.get(page);
  if (current) return current;
  if (warming.size >= 2) return;
  const pending = load();
  warming.set(page, pending);
  try { await pending; }
  finally { if (warming.get(page) === pending) warming.delete(page); }
}

export function usePagePosition(page: PageKey, direct: boolean): void {
  useLayoutEffect(() => {
    const scope = resourceGeneration();
    const root = document.scrollingElement ?? document.documentElement;
    const target = direct ? 0 : positions.get(page) ?? 0;
    root.scrollTop = target;
    let observer: ResizeObserver | undefined;
    const stop = () => observer?.disconnect();
    if (target > root.scrollTop) {
      observer = new ResizeObserver(() => {
        root.scrollTop = target;
        if (root.scrollTop >= target) stop();
      });
      observer.observe(document.body);
    }
    const events = ['wheel', 'touchstart', 'pointerdown', 'keydown'];
    for (const event of events) window.addEventListener(event, stop, { passive: true });
    return () => {
      stop();
      for (const event of events) window.removeEventListener(event, stop);
      if (!direct && scope === resourceGeneration()) positions.set(page, root.scrollTop);
    };
  }, [page, direct]);
}
