import { getDashboardSection, type DashboardSections } from '../api/dashboard';
import { useResource } from './useResource';

export function useDashboardSnapshot<K extends keyof DashboardSections>(section: K) {
  return useResource(['dashboard', section], signal => getDashboardSection(section, signal), {
    staleMs: 15_000, maxAgeMs: 60_000, pollMs: 30_000,
  });
}
