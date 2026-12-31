import { createContext, useContext, useId, useLayoutEffect, useState, type Dispatch, type SetStateAction } from 'react';
import { keyOf, resourceGeneration, updateResource, type Loader, type ResourceKey } from '../../hooks/resourceStore';
import { useResource } from '../../hooks/useResource';

export interface ActiveSettingsPanel {
  id: string;
  dirty: boolean;
  reading: boolean;
  refresh: () => Promise<void>;
}
export const SettingsPanelContext = createContext<Dispatch<SetStateAction<ActiveSettingsPanel | undefined>> | null>(null);

function changed(base: object, current: object): boolean {
  if (base === current) return false;
  if ('revision' in base && 'revision' in current && base.revision && current.revision) {
    return base.revision !== current.revision;
  }
  return keyOf([base]) !== keyOf([current]);
}

// Pin the original server revision, never the user-entered values or replacement secrets.
export function useSettingsDraft<T extends object>(prefix: ResourceKey, load: Loader<T>) {
  const id = useId();
  const key = [...prefix, id];
  const register = useContext(SettingsPanelContext);
  const resource = useResource(key, load, { volatile: true });
  const [scope] = useState(resourceGeneration);
  const [base, setBase] = useState<T>();
  const denied = scope !== resourceGeneration() || !!(resource.error && 'status' in resource.error
    && [401, 403, 404, 410].includes(Number(resource.error.status)));
  useLayoutEffect(() => { if (denied) setBase(undefined); }, [denied]);
  const source = denied ? undefined : base ?? resource.data;
  const dirty = !!base && !denied;
  const conflict = !!(dirty && resource.data && changed(base, resource.data));
  const reading = resource.loading || resource.refreshing;
  const canSubmit = !!resource.data && !reading && !conflict && !denied && !resource.error;
  const { refresh } = resource;
  useLayoutEffect(() => {
    if (!register) return;
    register({ id, dirty, reading, refresh });
    return () => register(active => active?.id === id ? undefined : active);
  }, [id, register, dirty, reading, refresh]);
  const edit = () => setBase(source);
  const saved = (next: T) => {
    if (scope !== resourceGeneration()) return;
    updateResource(key, () => next);
    setBase(undefined);
  };
  return { ...resource, source, edit, saved, denied, conflict, dirty, canSubmit, discard: () => setBase(undefined) };
}
