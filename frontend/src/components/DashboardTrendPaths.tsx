import type { DashboardSnapshot } from '../types/dashboard';

type Series = {
  key: 'cpu_percent' | 'memory_percent' | 'disk_percent';
  color: string;
};

type Props = {
  data: DashboardSnapshot['resource_trends'];
  series: readonly Series[];
  x: (index: number) => number;
  y: (value: number) => number;
  baseline: number;
};

export function DashboardTrendPaths({ data, series, x, y, baseline }: Props) {
  // A gap must break both the line and its fill, even if the other series have data.
  const segments = series.flatMap(({ key, color }) => {
    const groups: { points: string[]; first: number; last: number }[] = [];
    data.forEach((row, index) => {
      const value = row[key];
      if (value == null) return;
      const point = `${x(index)},${y(value)}`;
      const current = groups.at(-1);
      if (current && current.last === index - 1) {
        current.points.push(point);
        current.last = index;
      } else {
        groups.push({ points: [point], first: index, last: index });
      }
    });
    return groups.filter(group => group.points.length > 1).map(group => ({ ...group, key, color }));
  });
  return <>
    {segments.map(({ key, first, last, points }) => (
      <path key={`${key}-area-${first}`} className="preview-chart-area"
        d={`M ${points.join(' L ')} L ${x(last)},${baseline} L ${x(first)},${baseline} Z`}
        fill={`url(#overview-area-${key})`} />
    ))}
    {segments.map(({ key, first, points, color }) => (
      <polyline key={`${key}-${first}`} points={points.join(' ')}
        style={{ stroke: color }} vectorEffect="non-scaling-stroke" />
    ))}
  </>;
}
