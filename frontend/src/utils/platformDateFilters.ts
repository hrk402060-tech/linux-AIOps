import dayjs from 'dayjs';
import utc from 'dayjs/plugin/utc';
import timezone from 'dayjs/plugin/timezone';
import { getPlatformTimezone } from './platformPreferences';

dayjs.extend(utc);
dayjs.extend(timezone);

export function platformDateFilters(
  filters: Record<string, string>, zone = getPlatformTimezone(),
): Record<string, string> {
  const query = { ...filters };
  if (filters.since) query.since = dayjs.tz(filters.since, zone).toISOString();
  if (filters.until) {
    // Resolve both midnights independently for DST. The API includes the last microsecond.
    const next = dayjs.utc(filters.until).add(1, 'day').format('YYYY-MM-DD');
    query.until = dayjs.tz(next, zone).subtract(1, 'millisecond').toISOString().replace('.999Z', '.999999Z');
  }
  return query;
}
