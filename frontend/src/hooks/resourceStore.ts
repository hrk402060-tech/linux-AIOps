import { reconcileJson } from './resourceValues';

export type ResourceKey = readonly unknown[];
export type Loader<T> = (signal: AbortSignal) => Promise<T>;
export interface Policy { staleMs?: number; maxAgeMs?: number }
interface Snapshot {
  data?: unknown;
  error: Error | null;
  updatedAt: number;
  fetching: boolean;
}
interface Entry {
  id: string;
  domain: string;
  snapshot: Snapshot;
  invalid: boolean;
  maxAgeMs: number;
  listeners: Set<() => void>;
  observers: Set<() => void>;
  flight?: { controller: AbortController; promise: Promise<void> };
  lastController?: AbortController;
  renewal?: number;
  expiry?: number;
}

const entries = new Map<string, Entry>();
const initial: Snapshot = { error: null, updatedAt: 0, fetching: false };
const resetListeners = new Set<() => void>();
let generation = 0;
export const resourceGeneration = (): number => generation;
export function onResourceReset(callback: () => void): void { resetListeners.add(callback); }
export function keyOf(key: ResourceKey): string {
  return JSON.stringify(key, (_, value: unknown) =>
    value && typeof value === 'object' && !Array.isArray(value)
      ? Object.fromEntries(Object.entries(value).sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0))
      : value);
}

function publish(entry: Entry, snapshot: Snapshot): void {
  entry.snapshot = snapshot;
  for (const listener of entry.listeners) listener();
}

function cancel(entry: Entry): void {
  entry.flight = undefined;
  entry.lastController?.abort();
  entry.lastController = undefined;
}

export function cancelWhenUnused(entry: Entry, discard = false): void {
  // A same-turn remount (including Strict Mode) can still take over this request.
  queueMicrotask(() => {
    if (entry.listeners.size || entries.get(entry.id) !== entry) return;
    if (discard) return remove(entry);
    cancel(entry);
    if (entry.snapshot.fetching) entry.snapshot = { ...entry.snapshot, fetching: false };
  });
}

function remove(entry: Entry): void {
  if (entries.get(entry.id) !== entry) return;
  entries.delete(entry.id);
  entry.snapshot = initial;
  cancel(entry);
  window.clearTimeout(entry.renewal);
  window.clearTimeout(entry.expiry);
}

export function resetResources(reason = '会话已失效'): void {
  generation++;
  for (const reset of resetListeners) reset();
  for (const entry of [...entries.values()]) {
    remove(entry);
    publish(entry, { ...initial, error: new Error(reason) });
  }
}

window.addEventListener('sentinel:session-expired', () => resetResources());

function waitForNetwork(entry: Entry): void {
  cancel(entry);
  fail(entry, new Error('当前网络离线，连接恢复后将自动重试'));
}

window.addEventListener('offline', () => {
  for (const entry of [...entries.values()]) {
    if (entry.flight) waitForNetwork(entry);
  }
});

export function expired(entry: Entry): boolean {
  return entry.snapshot.data !== undefined && Date.now() - entry.snapshot.updatedAt >= entry.maxAgeMs;
}

function scheduleExpiry(entry: Entry): void {
  window.clearTimeout(entry.renewal);
  window.clearTimeout(entry.expiry);
  const remaining = entry.snapshot.updatedAt + entry.maxAgeMs - Date.now();
  // A failed renewal must never extend the time that the old result can be displayed.
  const lead = Math.min(15_000, entry.maxAgeMs / 10);
  entry.renewal = window.setTimeout(() => {
    if (!document.hidden && navigator.onLine) entry.observers.values().next().value?.();
  }, Math.max(0, remaining - lead));
  entry.expiry = window.setTimeout(() => {
    if (!entry.listeners.size) return remove(entry);
    if (!navigator.onLine) return waitForNetwork(entry);
    publish(entry, { ...initial, fetching: !!entry.flight, error: entry.snapshot.error });
    if (!document.hidden) entry.observers.values().next().value?.();
  }, Math.max(0, remaining));
}

export function resourceEntry(key: ResourceKey, policy: Policy = {}): Entry {
  const id = keyOf(key);
  const entry: Entry = entries.get(id) ?? {
    id, domain: String(key[0]), snapshot: initial, invalid: false,
    listeners: new Set(), observers: new Set(), maxAgeMs: policy.maxAgeMs ?? 300_000,
  };
  entries.delete(id);
  entries.set(id, entry);
  if (policy.maxAgeMs !== undefined && entry.maxAgeMs > policy.maxAgeMs) {
    entry.maxAgeMs = policy.maxAgeMs;
    if (entry.snapshot.data !== undefined) scheduleExpiry(entry);
  }
  if (expired(entry) && !entry.listeners.size) {
    window.clearTimeout(entry.renewal);
    window.clearTimeout(entry.expiry);
    entry.snapshot = initial;
  }
  for (const candidate of entries.values()) {
    if (entries.size <= 64) break;
    if (!candidate.listeners.size && candidate !== entry) remove(candidate);
  }
  return entry;
}

export function denyResource(domain: string | undefined, error: Error): void {
  for (const item of [...entries.values()]) {
    if (domain !== undefined && item.domain !== domain) continue;
    cancel(item);
    window.clearTimeout(item.renewal);
    window.clearTimeout(item.expiry);
    publish(item, { ...initial, error });
  }
}

function readFailure(cause: unknown): Error {
  // DOMException may not inherit Error in the current realm. Keep HTTP errors intact.
  if (cause && typeof cause === 'object' && 'name' in cause && !('status' in cause)) {
    const { name } = cause;
    if (name === 'TimeoutError' || name === 'AbortError') {
      const message = name === 'TimeoutError' ? '读取超时，请检查网络连接后重试' : '读取已取消，请重试';
      return Object.assign(new Error(message, { cause }), { name });
    }
  }
  return cause instanceof Error ? cause : new Error(String(cause));
}

function fail(entry: Entry, cause: unknown): void {
  const error = readFailure(cause);
  const status = 'status' in error ? error.status : null;
  if (status === 401 || status === 403) {
    // Other pages of the same list may contain data protected by the same grant.
    return denyResource(status === 403 ? entry.domain : undefined, error);
  }
  const removed = status === 404 || status === 410;
  if (removed) {
    window.clearTimeout(entry.renewal);
    window.clearTimeout(entry.expiry);
  }
  publish(entry, { ...(removed || expired(entry) ? initial : entry.snapshot), error, fetching: false });
}

export function fetchResource<T>(entry: Entry, load: Loader<T>, staleMs = 0): Promise<void> {
  if (entries.get(entry.id) !== entry) return Promise.resolve();
  if (entry.flight) return entry.flight.promise;
  const { data, updatedAt, error } = entry.snapshot;
  if (!entry.invalid && data !== undefined && !error && Date.now() - updatedAt < staleMs && !expired(entry)) {
    return Promise.resolve();
  }
  if (!navigator.onLine) {
    waitForNetwork(entry);
    return Promise.resolve();
  }
  const controller = new AbortController();
  const current = () => entry.flight?.controller === controller && entries.get(entry.id) === entry;
  let request: Promise<T>;
  try { request = Promise.resolve(load(controller.signal)); }
  catch (cause) { request = Promise.reject(cause); }
  const promise = request.then(value => {
    if (!current()) return;
    const next = reconcileJson(entry.snapshot.data, value);
    entry.invalid = false;
    entry.flight = undefined;
    publish(entry, { data: next, updatedAt: Date.now(), error: null, fetching: false });
    scheduleExpiry(entry);
  }).catch((cause: unknown) => {
    if (!current()) return;
    entry.flight = undefined;
    fail(entry, cause);
  });
  entry.lastController = controller;
  entry.flight = { controller, promise };
  publish(entry, { ...(expired(entry) ? initial : entry.snapshot), fetching: true });
  return promise;
}

export function prefetchResource<T>(key: ResourceKey, load: Loader<T>, policy: Policy = {}): Promise<void> {
  return fetchResource(resourceEntry(key, policy), load, policy.staleMs ?? 15_000);
}

export function readResource<T>(key: ResourceKey): T | undefined {
  const entry = entries.get(keyOf(key));
  return entry && !expired(entry) ? entry.snapshot.data as T | undefined : undefined;
}

export function updateResource<T>(key: ResourceKey, updater: (data: T) => T): void {
  const entry = entries.get(keyOf(key));
  if (!entry || entry.snapshot.data === undefined || expired(entry)) return;
  // An invalidation already replaced the pre-write flight with an authoritative read.
  const next = updater(entry.snapshot.data as T);
  if (!entry.invalid && entry.flight) cancel(entry);
  publish(entry, { ...entry.snapshot, data: next, fetching: !!entry.flight });
}

function invalidateEntry(entry: Entry): void {
  cancel(entry);
  entry.invalid = true;
  const refresh = entry.observers.values().next().value;
  if (refresh && !document.hidden && navigator.onLine) refresh();
  else if (entry.snapshot.fetching) publish(entry, { ...entry.snapshot, fetching: false });
}

export function invalidateResource(key: ResourceKey): void {
  const entry = entries.get(keyOf(key));
  if (entry) invalidateEntry(entry);
}

export function invalidateResources(domains: readonly string[]): void {
  for (const entry of [...entries.values()]) {
    if (domains.includes(entry.domain)) invalidateEntry(entry);
  }
}
