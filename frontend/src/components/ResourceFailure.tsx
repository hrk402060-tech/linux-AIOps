import { Alert, Button } from 'antd';

interface ResourceFailureProps {
  title: string;
  error: Error | null;
  retained: boolean;
  refresh: () => Promise<void>;
}

export function ResourceFailure({ title, error, retained, refresh }: ResourceFailureProps) {
  if (!error) return null;
  return <Alert type={retained ? 'warning' : 'error'} showIcon
    message={retained ? `${title}刷新失败，已保留上次数据` : `${title}读取失败`}
    description={error.message} action={<Button onClick={() => void refresh()}>重试</Button>} />;
}
