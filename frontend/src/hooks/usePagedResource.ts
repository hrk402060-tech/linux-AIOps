import { useCallback, useLayoutEffect } from 'react';
import { keyOf, type Policy, type ResourceKey } from './resourceStore';
import { usePageState, useResource } from './useResource';

type Options = Policy & { enabled?: boolean; volatile?: boolean; pollMs?: number; pageStateKey?: string | null };

export function usePagedResource<T>(
  key: ResourceKey, load: (page: number, signal: AbortSignal) => Promise<T>, options: Options = {},
) {
  const { enabled = true, volatile = true, maxAgeMs = 60_000, staleMs } = options;
  const scope = keyOf([key, enabled]);
  const [position, setPosition] = usePageState(options.pageStateKey ?? null, { scope, requested: 1, displayed: 1 });
  const { requested, displayed } = position.scope === scope ? position : { requested: 1, displayed: 1 };
  const query = useResource([...key, requested], signal => load(requested, signal),
    { enabled, volatile, maxAgeMs, staleMs, pollMs: options.pollMs });
  const status = query.error && 'status' in query.error ? Number(query.error.status) : 0;
  const removed = [401, 403, 404, 410].includes(status);
  // Keep the previous subscription only until the new page is ready. This also
  // lets expiry, permission loss and invalidations apply to retained rows.
  const previous = useResource([...key, displayed], signal => load(displayed, signal), {
    enabled: enabled && requested !== displayed && !removed && query.data === undefined,
    volatile, maxAgeMs, staleMs: Infinity,
  });
  const retained = previous.data !== undefined;
  const page = retained ? displayed : requested;
  useLayoutEffect(() => {
    if (position.scope !== scope || displayed !== page) {
      setPosition({ scope, requested, displayed: page });
    }
  }, [position.scope, scope, requested, displayed, page]);
  const setPage = useCallback((next: number) => {
    setPosition({ scope, requested: next, displayed: page });
  }, [scope, page]);
  // A pending search can be committed by a page click. Never retain rows across scopes.
  const setPageForKey = useCallback((next: number, nextKey: ResourceKey) => {
    const nextScope = keyOf([nextKey, enabled]);
    setPosition({ scope: nextScope, requested: next, displayed: nextScope === scope ? page : next });
  }, [enabled, scope, page]);
  return {
    ...query, page, requestedPage: requested, setPage, setPageForKey,
    data: retained ? previous.data : query.data,
    updatedAt: retained ? previous.updatedAt : query.updatedAt,
    loading: !retained && query.loading,
    refreshing: query.refreshing || (retained && query.loading),
  };
}
