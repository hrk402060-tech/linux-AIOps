import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import type { Dispatch, SetStateAction } from 'react';
import {
  cancelWhenUnused, expired, fetchResource, keyOf, onResourceReset, resourceEntry, resourceGeneration,
  type Loader, type Policy, type ResourceKey,
} from './resourceStore';

interface Options<T> extends Policy {
  enabled?: boolean;
  pollMs?: number | ((data: T | undefined) => number);
  cancelOnUnmount?: boolean;
  volatile?: boolean;
}
const pageState = new Map<string, unknown>();
export const ResourceVisibility = createContext(true);
export const useViewVisible = () => useContext(ResourceVisibility);
onResourceReset(() => pageState.clear());

export function readPageState<T>(key: string): T | undefined {
  return pageState.get(key) as T | undefined;
}

// Observe a prior result's expiry and revocation without fetching or renewing its lifetime.
export function useCachedResource<T>(key: ResourceKey | null): T | undefined {
  const id = key && keyOf(key);
  const generation = resourceGeneration();
  const entry = useMemo(() => key && resourceEntry(key), [id, generation]);
  const subscribe = useCallback((notify: () => void) => {
    entry?.listeners.add(notify);
    return () => { entry?.listeners.delete(notify); };
  }, [entry]);
  const snapshot = useSyncExternalStore(subscribe, () => entry?.snapshot);
  return entry && !expired(entry) ? snapshot?.data as T | undefined : undefined;
}

export function usePageState<T>(key: string | null, initial: T | (() => T)): [T, Dispatch<SetStateAction<T>>] {
  const [value, setValue] = useState<T>(() => {
    if (key && pageState.has(key)) return pageState.get(key) as T;
    return typeof initial === 'function' ? (initial as () => T)() : initial;
  });
  const scope = useRef(resourceGeneration());
  useLayoutEffect(() => {
    if (!key || scope.current !== resourceGeneration()) return;
    pageState.delete(key);
    pageState.set(key, value);
    if (pageState.size > 160) pageState.delete(pageState.keys().next().value!);
  }, [key, value]);
  return [value, setValue];
}

export function useResource<T>(key: ResourceKey, load: Loader<T>, options: Options<T> = {}) {
  const { enabled = true, staleMs = 15_000, maxAgeMs, cancelOnUnmount = false } = options;
  const discard = !!options.volatile;
  const visible = useViewVisible();
  const id = keyOf(key);
  const entry = useMemo(() => resourceEntry(key, { maxAgeMs }), [id, maxAgeMs, enabled]);
  const loader = useRef(load);
  useLayoutEffect(() => { loader.current = load; });
  const refresh = useCallback(() => enabled ? fetchResource(entry, loader.current) : Promise.resolve(), [entry, enabled]);
  const subscribe = useCallback((notify: () => void) => {
    if (!enabled) return () => undefined;
    entry.listeners.add(notify);
    if (visible) entry.observers.add(refresh);
    return () => {
      entry.listeners.delete(notify);
      entry.observers.delete(refresh);
      if (cancelOnUnmount || discard) cancelWhenUnused(entry, discard);
    };
  }, [entry, enabled, refresh, cancelOnUnmount, discard, visible]);
  const snapshot = useSyncExternalStore(subscribe, () => entry.snapshot);
  const data = enabled && !expired(entry) ? snapshot.data as T | undefined : undefined;
  const pollMs = typeof options.pollMs === 'function' ? options.pollMs(data) : options.pollMs;
  useEffect(() => {
    if (!enabled || !visible) return;
    const recheck = () => { if (!document.hidden) void fetchResource(entry, loader.current, staleMs); };
    recheck();
    window.addEventListener('online', recheck);
    window.addEventListener('focus', recheck);
    document.addEventListener('visibilitychange', recheck);
    return () => {
      window.removeEventListener('online', recheck);
      window.removeEventListener('focus', recheck);
      document.removeEventListener('visibilitychange', recheck);
    };
  }, [entry, enabled, staleMs, visible]);
  useEffect(() => {
    if (!enabled || !visible || !pollMs || pollMs <= 0) return;
    const timer = window.setInterval(() => {
      if (!document.hidden && navigator.onLine) void refresh();
    }, pollMs);
    return () => window.clearInterval(timer);
  }, [enabled, visible, pollMs, refresh]);
  const refreshConfirmed = async (): Promise<boolean> => {
    const pending = refresh();
    const controller = entry.flight?.controller;
    await pending;
    return !!controller && !controller.signal.aborted && !entry.invalid && !entry.flight
      && entry.snapshot.data !== undefined && !expired(entry) && !entry.snapshot.error;
  };
  return {
    data, refresh, refreshConfirmed, error: enabled ? snapshot.error : null, updatedAt: enabled ? snapshot.updatedAt : 0,
    loading: enabled && data === undefined && (!snapshot.error || snapshot.fetching),
    refreshing: enabled && data !== undefined && snapshot.fetching,
  };
}
