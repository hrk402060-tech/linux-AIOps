function record(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && Object.getPrototypeOf(value) === Object.prototype;
}

// Reconcile a complete server response. Absence means deletion; ordering belongs to the server.
export function reconcileJson(previous: unknown, next: unknown): unknown {
  if (previous === next) return previous;
  if (Array.isArray(previous) && Array.isArray(next)) {
    const rows = new Map<unknown, unknown>();
    for (const row of previous) if (record(row) && row.id != null) rows.set(row.id, row);
    const values = next.map((item: unknown, i) => reconcileJson(
      record(item) && item.id != null ? rows.get(item.id) : previous[i], item,
    ));
    return values.length === previous.length && values.every((item, i) => item === previous[i]) ? previous : values;
  }
  if (!record(previous) || !record(next)) return next;
  const keys = Object.keys(next);
  const values = keys.map(key => [key, reconcileJson(previous[key], next[key])] as const);
  if (Object.keys(previous).length === keys.length && values.every(([k, v]) => previous[k] === v)) return previous;
  return Object.fromEntries(values);
}
