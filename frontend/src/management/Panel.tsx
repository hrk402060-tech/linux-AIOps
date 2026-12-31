import type { ReactNode } from 'react';
import { Alert, Button, Skeleton } from 'antd';
import { RefreshCw } from 'lucide-react';
import { ResourceFailure } from '../components/ResourceFailure';
import { formatPlatformDateTime } from '../utils/platformPreferences';

interface Query {
  error: Error | null; data: unknown; loading: boolean; refreshing: boolean;
  updatedAt: number; refresh: () => Promise<void>;
}
export const date = (value?: string | null) => value ? formatPlatformDateTime(value) : '—';
export function Panel({ title, query, tools, children }: {
  title: string; query: Query; tools?: ReactNode; children: ReactNode;
}) {
  return <section>
    <div className="bar">
      <h1>{title}</h1>{tools}
      <Button aria-label={`刷新${title}`} title="刷新" icon={<RefreshCw size={16} />}
        loading={query.loading || query.refreshing} onClick={() => void query.refresh()} />
    </div>
    <ResourceFailure title={title} {...query} retained={!!query.data} />
    {query.loading ? <Skeleton active /> : children}
  </section>;
}
export function Failure({ error }: { error: string }) {
  return error ? <Alert type="error" showIcon message={error} /> : null;
}
