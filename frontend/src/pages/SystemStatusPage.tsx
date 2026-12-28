import { Button, Skeleton } from 'antd';
import { RefreshCw } from 'lucide-react';
import { getSystemStatus } from '../api/system';
import { useResource } from '../hooks/useResource';
import { PlatformStatus } from './PlatformStatus';
import { ResourceFailure } from '../components/ResourceFailure';

export function SystemStatusPage() {
  const { data: status, error, updatedAt, loading, refresh } = useResource(
    ['system', 'status'], getSystemStatus, { staleMs: 10_000, pollMs: 30_000 },
  );
  return <section className="system-status-page">
    <div className="page-heading"><div><h1>平台状态</h1><p className="page-subtitle">查看平台版本、存储、采集调度与安全边界。</p></div>
      <Button aria-label="刷新平台状态" icon={<RefreshCw size={17} />} onClick={() => void refresh()}>刷新</Button>
    </div>
    <ResourceFailure title="平台状态" error={error} updatedAt={updatedAt} retained={!!status} refresh={refresh} />
    {status ? <PlatformStatus status={status} /> : loading ? <Skeleton active /> : null}
  </section>;
}
