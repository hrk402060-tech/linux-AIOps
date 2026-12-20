import { useId, useLayoutEffect, useState } from 'react';
import { resourceGeneration, updateResource, type Loader, type ResourceKey } from '../../hooks/resourceStore';
import { useResource } from '../../hooks/useResource';

// Pin the original server revision, never the user-entered values or replacement secrets.
export function useSettingsDraft<T extends object>(prefix: ResourceKey, load: Loader<T>) {
  const key = [...prefix, useId()];
  const resource = useResource(key, load, { volatile: true });
  const [scope] = useState(resourceGeneration);
  const [base, setBase] = useState<T>();
  const denied = scope !== resourceGeneration() || !!(resource.error && 'status' in resource.error
    && (resource.error.status === 401 || resource.error.status === 403));
  useLayoutEffect(() => { if (denied) setBase(undefined); }, [denied]);
  const source = denied ? undefined : base ?? resource.data;
  const edit = () => setBase(source);
  const saved = (next: T) => {
    if (scope !== resourceGeneration()) return;
    updateResource(key, () => next);
    setBase(undefined);
  };
  return { ...resource, source, edit, saved, denied, discard: () => setBase(undefined) };
}
