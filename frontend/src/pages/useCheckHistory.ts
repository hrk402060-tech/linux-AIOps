import { useState } from 'react';
import { resourceGeneration, updateResource } from '../hooks/resourceStore';
import { usePageState, useResource } from '../hooks/useResource';

type HistoryDomain = 'scan-schedules' | 'baselines' | 'exposures' | 'credential-risks';

export function useCheckHistory<T extends { id: string }>(domain: HistoryDomain, read: () => Promise<T[]>) {
  const key = [domain, 'history'];
  // The three result endpoints also include evidence. Drop it when the last view is closed.
  const resource = useResource(key, read, { volatile: domain !== 'scan-schedules', maxAgeMs: 60_000 });
  const generation = resourceGeneration();
  const [page, setPage] = usePageState(`${domain}:page`, 1);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const rows = resource.data ?? [];
  const selected = rows.find((item) => item.id === selectedId) ?? null;
  const setSelected = (row: T | null) => setSelectedId(row?.id ?? null);
  const setRows = (updater: (previous: T[]) => T[]) => {
    if (resourceGeneration() === generation) updateResource(key, updater);
  };
  const pagination = {
    current: Math.min(page, Math.max(1, Math.ceil(rows.length / 10))),
    pageSize: 10, showSizeChanger: false, onChange: setPage,
  };
  return { ...resource, selected, setSelected, setRows, rows, pagination };
}
