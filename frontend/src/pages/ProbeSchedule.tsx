import { useState } from 'react';
import { Alert, InputNumber, Modal, Space, Switch, Tag } from 'antd';
import { saveProbeSchedule, type ProbeSchedule } from '../api/probes';
import type { ProbeRow } from '../api/probeList';
import { formatPlatformDateTime } from '../utils/platformPreferences';

const labels: Record<ProbeSchedule['last_status'], string> = {
  off: '已关闭', pending: '等待首次执行', running: '结果待确认',
  healthy: '通过', unhealthy: '未通过', error: '执行异常', blocked: '计划已暂停',
};

export function ScheduleCell({ plan }: { plan: ProbeSchedule | null | undefined }) {
  if (plan?.last_status === 'blocked') return <Tag color="warning">计划已暂停</Tag>;
  if (!plan?.interval_minutes) return <>手动</>;
  return <div>
    <div>每 {plan.interval_minutes} 分钟</div>
    {plan.next_at && <small>下次 {formatPlatformDateTime(plan.next_at, { hour12: false })}</small>}
    {plan.last_status !== 'pending' && <div>上次：{labels[plan.last_status]}</div>}
  </div>;
}

export function ProbeScheduleEditor({ row, canEnable, close }: {
  row: ProbeRow; canEnable: boolean; close: () => void;
}) {
  const plan = row.schedule;
  const [enabled, setEnabled] = useState(Boolean(plan?.interval_minutes));
  const [minutes, setMinutes] = useState<number | null>(plan?.interval_minutes ?? 5);
  const [saving, setSaving] = useState(false);
  const [failure, setFailure] = useState('');
  const valid = enabled ? canEnable && minutes !== null && Number.isInteger(minutes)
    && minutes >= 1 && minutes <= 1440 : Boolean(plan?.interval_minutes);
  const save = async () => {
    if (!valid || saving) return;
    setSaving(true);
    setFailure('');
    try {
      await saveProbeSchedule(row.id, enabled ? minutes : null, plan?.version ?? 0);
      close();
    } catch (reason) {
      setFailure(reason instanceof Error ? reason.message : '未确认计划是否已保存，请刷新核对');
    } finally { setSaving(false); }
  };
  return <Modal title="定时拨测" open onCancel={close} onOk={() => void save()}
    okText="保存计划" cancelText="取消" confirmLoading={saving}
    closable={!saving} keyboard={!saving} maskClosable={!saving} cancelButtonProps={{ disabled: saving }}
    okButtonProps={{ disabled: !valid || saving }}>
    <Space direction="vertical" size="middle" style={{ width: '100%', overflowWrap: 'anywhere' }}>
      <div><strong>{row.name}</strong><div>{row.method} {row.url}</div></div>
      {plan?.last_status === 'blocked' && <Alert showIcon type="warning"
        message="计划已暂停，请核对管理员授权、业务关联、目标地址和批准网段。" />}
      {failure && <Alert showIcon type="error" message={failure} />}
      <Space><Switch aria-label="启用定时拨测" checked={enabled} disabled={saving || (!canEnable && !enabled)}
        onChange={setEnabled} />启用定时拨测</Space>
      {enabled && <Space wrap>间隔<InputNumber aria-label="间隔分钟数" value={minutes} disabled={saving}
        min={1} max={1440} step={1} onChange={setMinutes} />分钟（1 至 1440）</Space>}
      {enabled && !canEnable && <Alert type="warning" message="目标或批准网段不可用，当前仅可关闭计划。" />}
    </Space>
  </Modal>;
}
