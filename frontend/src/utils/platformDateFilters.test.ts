import { expect, it } from 'vitest';
import { platformDateFilters } from './platformDateFilters';

it.each([
  ['Asia/Shanghai', '2026-12-22', '2026-12-21T16:00:00.000Z', '2026-12-22T15:59:59.999999Z'],
  ['America/New_York', '2026-03-08', '2026-03-08T05:00:00.000Z', '2026-03-09T03:59:59.999999Z'],
  ['America/New_York', '2026-11-01', '2026-11-01T04:00:00.000Z', '2026-11-02T04:59:59.999999Z'],
])('uses both local midnights for %s on %s', (zone, day, since, until) => {
  const filters = { source: 'report', since: day, until: day };
  expect(platformDateFilters(filters, zone)).toEqual({ source: 'report', since, until });
  expect(filters.since).toBe(day);
});

it('keeps non-date filters intact for an empty or a multi-day range', () => {
  expect(platformDateFilters({ source: 'report' }, 'UTC')).toEqual({ source: 'report' });
  expect(platformDateFilters({ since: '2026-12-30', until: '2027-01-01' }, 'UTC')).toEqual({
    since: '2026-12-30T00:00:00.000Z', until: '2027-01-01T23:59:59.999999Z',
  });
});
