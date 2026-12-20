import { useEffect, useRef } from 'react';
import { useResource } from '../../hooks/useResource';

export function useMonitoringRequest<T>(key: readonly unknown[], request: (signal: AbortSignal) => Promise<T>, revision: number) {
  const result = useResource(['monitoring', ...key], request, {
    staleMs: 15_000, pollMs: 60_000, maxAgeMs: 120_000, cancelOnUnmount: true,
  });
  const lastRevision = useRef(revision);
  const { refresh } = result;
  useEffect(() => {
    if (revision === lastRevision.current) return;
    lastRevision.current = revision;
    void refresh();
  }, [revision, refresh]);
  return result;
}
