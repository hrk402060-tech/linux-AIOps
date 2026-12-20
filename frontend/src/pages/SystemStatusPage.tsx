import { Alert, Button, Skeleton } from 'antd';
import { RefreshCw } from 'lucide-react';
import { getSystemStatus } from '../api/system';
import { useResource } from '../hooks/useResource';
import { PlatformStatus } from './PlatformStatus';

export function SystemStatusPage() {
  const { data: status, error, loading, refresh } = useResource(
    ['system', 'status'], getSystemStatus, { staleMs: 10_000, pollMs: 30_000 },
  );
  return <section className="system-status-page">
    <div className="page-heading"><h1>平台状态</h1>
      <Button aria-label="刷新平台状态" icon={<RefreshCw size={17} />} onClick={() => void refresh()}>刷新</Button>
    </div>
    {error ? <Alert type={status ? 'warning' : 'error'} showIcon message={error.message}
      action={<Button onClick={() => void refresh()}>重试</Button>} /> : null}
    {status ? <PlatformStatus status={status} /> : loading ? <Skeleton active /> : null}
  </section>;
}
