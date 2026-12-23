import { DatePicker } from 'antd';
import dayjs from 'dayjs';
import type { Dispatch, SetStateAction } from 'react';

type Filters = Record<string, string>;

export function PlatformDateRange({ filters, setFilters, onResetPage }: {
  filters: Filters;
  setFilters: Dispatch<SetStateAction<Filters>>;
  onResetPage: () => void;
}) {
  return <DatePicker.RangePicker
    value={filters.since && filters.until ? [dayjs(filters.since), dayjs(filters.until)] : null}
    onChange={(_, [since, until]) => {
      onResetPage();
      setFilters(current => {
        const next = { ...current };
        if (since && until) return { ...next, since, until };
        delete next.since;
        delete next.until;
        return next;
      });
    }} />;
}
