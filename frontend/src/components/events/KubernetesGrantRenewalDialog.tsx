import { useState } from 'react';
import { Alert, DatePicker, Form, Input, Modal } from 'antd';
import dayjs, { type Dayjs } from 'dayjs';
import type { DiagnosticGrant, KubernetesGrantRenewal } from '../../api/diagnostics';
import { formatPlatformDateTime } from '../../utils/platformPreferences';

const day = 86_400_000;

function tokenExpiry(token: string, config: DiagnosticGrant['kubernetes_config']): number {
  const parts = token.split('.');
  if (!config || parts.length !== 3 || parts.some((part) => !/^[A-Za-z0-9_-]+$/.test(part))) return 0;
  try {
    const claims = JSON.parse(atob(parts[1].replace(/-/g, '+').replace(/_/g, '/'))) as { sub?: unknown; exp?: unknown };
    if (claims.sub !== `system:serviceaccount:${config.service_account_namespace}:${config.service_account_name}`
      || typeof claims.exp !== 'number' || !Number.isSafeInteger(claims.exp * 1000) || !Number.isInteger(claims.exp)) return 0;
    return claims.exp * 1000;
  } catch { return 0; }
}

export function KubernetesGrantRenewalDialog({ grant, busy, canSubmit, error, onCancel, onRenew }: {
  canSubmit: boolean; error: string;
  grant: DiagnosticGrant; busy: boolean; onCancel: () => void; onRenew: (payload: KubernetesGrantRenewal) => void;
}) {
  const [token, setToken] = useState('');
  const [expiresAt, setExpiresAt] = useState<Dayjs | null>(null);
  const [confirmation, setConfirmation] = useState('');
  const [reason, setReason] = useState('');
  const config = grant.kubernetes_config;
  const expiry = tokenExpiry(token.trim(), config);
  const now = Date.now();
  const selectedTime = expiresAt?.valueOf() ?? 0;
  const deadline = Math.min(expiry, now + 90 * day);
  const timeError = selectedTime > 0 && selectedTime <= Math.max(now, Date.parse(grant.expires_at))
    ? '新有效期须晚于当前时间及原有效期' : selectedTime > deadline ? '不得超过 Token 有效期或 90 天' : '';
  const sensitiveReason = Boolean(token.trim() && reason.includes(token.trim())) || /(?:eyJ|e30)[\w-]*\.[\w-]+\.[\w-]+/.test(reason);
  const ready = canSubmit && selectedTime > 0 && !timeError && !sensitiveReason
    && confirmation.trim() === grant.asset_name && reason.trim().length >= 3;
  return <Modal title="续期 Kubernetes 只读授权" className="grant-renewal" centered width={600}
    open okText="验证并续期" cancelText="取消" onCancel={onCancel}
    confirmLoading={busy} closable={!busy} keyboard={!busy} maskClosable={!busy} cancelButtonProps={{ disabled: busy }}
    okButtonProps={{ disabled: busy || !ready }} onOk={() => {
      if (!ready || busy || !expiresAt) return;
      onRenew({ token: token.trim(), expected_revision: grant.revision, expires_at: expiresAt.toISOString(),
        confirmation: confirmation.trim(), reason: reason.trim() });
    }}>
    <Form layout="vertical" disabled={busy}>
      {error ? <Alert type="error" showIcon message={error} style={{ marginBottom: 12 }} /> : null}
      <dl className="grant-summary">
        <dt>服务器</dt><dd><strong>{grant.asset_name}</strong> <span>{config?.endpoint}</span></dd>
        <dt>专用身份</dt><dd>{config?.service_account_namespace} / {config?.service_account_name}</dd>
        {!!config?.namespaces.length && <><dt>命名空间</dt><dd>{config.namespaces.join('、')}</dd></>}
        {!!config?.node_names?.length && <><dt>节点</dt><dd>{config.node_names.join('、')}</dd></>}
        <dt>原授权范围</dt><dd>{grant.action_ids.map((id) => ({
          'kubernetes.pods': 'Pod', 'kubernetes.events': '事件', 'kubernetes.workloads': '工作负载',
          'kubernetes.nodes': '节点就绪与压力',
        } as Record<string, string>)[id] ?? id).join('、')}</dd>
        <dt>原有效期</dt><dd>{formatPlatformDateTime(grant.expires_at)}</dd>
      </dl>
      <Form.Item label="新 ServiceAccount Token" required
        validateStatus={token && expiry <= now ? 'error' : undefined}
        help={token && expiry <= now ? '使用当前专用 ServiceAccount 的有效 Token' : undefined}>
        <Input.Password aria-label="新 ServiceAccount Token" value={token} maxLength={16384}
          autoComplete="new-password" visibilityToggle={false} onChange={(event) => {
            const value = event.target.value;
            const end = Math.min(tokenExpiry(value.trim(), config) - 60_000, Date.now() + 90 * day);
            setToken(value);
            setExpiresAt(end > Date.now() ? dayjs(end) : null);
          }} />
      </Form.Item>
      <Form.Item label="新有效期" required
        validateStatus={timeError ? 'error' : undefined} help={timeError || undefined}>
        <DatePicker aria-label="新有效期" value={expiresAt} onChange={setExpiresAt} showTime
          needConfirm={false} format="YYYY-MM-DD HH:mm:ss" style={{ width: '100%' }}
          placeholder="填入有效 Token 后自动计算" />
      </Form.Item>
      <Form.Item label="续期原因" required validateStatus={sensitiveReason ? 'error' : undefined}
        help={sensitiveReason ? '续期原因不能包含凭据' : undefined}>
        <Input.TextArea aria-label="续期原因" rows={2} placeholder="至少 3 个字符" maxLength={500} value={reason}
          onChange={(event) => setReason(event.target.value)} />
      </Form.Item>
      <Form.Item label="资产名称确认" required
        validateStatus={confirmation && confirmation.trim() !== grant.asset_name ? 'error' : undefined}
        help={confirmation && confirmation.trim() !== grant.asset_name ? `需输入：${grant.asset_name}` : undefined}>
        <Input aria-label="资产名称确认" placeholder={`需输入：${grant.asset_name}`} autoComplete="off" maxLength={100} value={confirmation}
          onChange={(event) => setConfirmation(event.target.value)} />
      </Form.Item>
    </Form>
  </Modal>;
}
