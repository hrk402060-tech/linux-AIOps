import { getDashboard } from '../api/dashboard';
import { useResource } from './useResource';

export function useDashboardSnapshot() {
  const snapshot = useResource(['dashboard'], getDashboard, {
    staleMs: 15_000, maxAgeMs: 60_000, pollMs: 30_000,
  });
  return snapshot;
}
