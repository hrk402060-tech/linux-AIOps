import { useEffect, useMemo, useState } from 'react';

import type { FleetOverview } from '../../types/monitoring';

function serverTime(value?: string | null): number {
  if (!value) return NaN;
  return Date.parse(/(?:Z|[+-]\d\d:?\d\d)$/i.test(value) ? value : `${value}Z`);
}

export function useFleetFreshness(fleet: FleetOverview | null, updatedAt?: number): FleetOverview | null {
  const [clock, setClock] = useState(Date.now);
  const receivedAt = useMemo(() => updatedAt ?? Date.now(), [fleet, updatedAt]);
  useEffect(() => {
    const timer = window.setInterval(() => setClock(Date.now()), 5_000);
    return () => window.clearInterval(timer);
  }, []);
  return useMemo(() => {
    if (!fleet) return null;
    const now = serverTime(fleet.generated_at) + Math.max(0, clock - receivedAt);
    return { ...fleet, assets: fleet.assets.map((asset) => {
      const age = now - serverTime(asset.latest_snapshot?.collected_at);
      const stale = asset.stale || !Number.isFinite(age)
        || age < 0 || age > fleet.stale_after_seconds * 1000;
      const start = serverTime(asset.policy.maintenance_start);
      const end = serverTime(asset.policy.maintenance_end);
      const inMaintenance = asset.lifecycle_status === 'enabled' && start < end && start <= now && now <= end;
      return { ...asset, stale, inMaintenance };
    }) };
  }, [fleet, clock, receivedAt]);
}
