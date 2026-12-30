import { Alert, Button } from 'antd';
import { formatPlatformDateTime } from '../utils/platformPreferences';

interface ResourceFailureProps {
  title: string;
  error: Error | null;
  retained: boolean;
  updatedAt: number;
  refresh: () => Promise<void>;
  page?: number;
  requestedPage?: number;
}

export function LastSuccessfulRead({ updatedAt, source }: { updatedAt: number; source?: string }) {
  const date = new Date(updatedAt);
  if (!(updatedAt > 0) || !Number.isFinite(date.getTime())) return null;
  return <div><time dateTime={date.toISOString()}>{source}上次成功读取：{formatPlatformDateTime(date)}</time></div>;
}

export function ResourceFailure({ title, error, retained, updatedAt, refresh, page, requestedPage }: ResourceFailureProps) {
  if (!error) return null;
  return <Alert type={retained ? 'warning' : 'error'} showIcon
    message={retained && page && requestedPage && page !== requestedPage
      ? `${title}第 ${requestedPage} 页读取失败，仍显示第 ${page} 页`
      : retained ? `${title}刷新失败，已保留上次数据` : `${title}读取失败`}
    description={<>{error.message}{retained && <LastSuccessfulRead updatedAt={updatedAt} />}</>}
    action={<Button onClick={() => void refresh()}>重试</Button>} />;
}
