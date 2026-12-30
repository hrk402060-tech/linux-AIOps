import { Tag } from 'antd';
import type { KubernetesCollectionState } from '../api/kubernetesOverview';

const labels: Record<KubernetesCollectionState, string> = {
  unobserved: '未采集', queued: '等待采集', running: '采集中', complete: '采集完成',
  partial: '部分成功', failed: '采集失败', cancelled: '采集已取消',
};

export function KubernetesCollectionTag({ state = 'unobserved' }: { state?: KubernetesCollectionState }) {
  const color = ['failed', 'cancelled'].includes(state) ? 'red' : state === 'partial' ? 'gold' : 'default';
  return <Tag color={color}>{labels[state] ?? '未知'}</Tag>;
}
