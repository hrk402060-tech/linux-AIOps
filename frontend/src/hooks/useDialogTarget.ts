import { useLayoutEffect, useRef } from 'react';
import { resourceGeneration } from './resourceStore';

// Each opening owns its reads and writes, even when the same account is reopened.
export function useDialogTarget() {
  const active = useRef<{ id: string; saving: boolean; current: () => boolean } | null>(null);
  const close = () => { active.current = null; };
  useLayoutEffect(() => close, []);
  const open = (id: string) => {
    const scope = resourceGeneration();
    const session = { id, saving: false, current: (): boolean => active.current === session && scope === resourceGeneration() };
    active.current = session;
    return session;
  };
  const startSave = (id: string) => {
    const session = active.current;
    if (!session || !session.current() || session.id !== id || session.saving) return;
    session.saving = true;
    return session;
  };
  return { open, close, startSave };
}
