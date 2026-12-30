import { Alert, Button, Modal } from 'antd';

export function MfaRecoveryDialog({ codes, onSaved }: { codes: string[]; onSaved: () => void }) {
  return <Modal title="MFA 已启用" open closable={false} maskClosable={false} keyboard={false}
    footer={<Button type="primary" onClick={onSaved}>保存恢复码并重新登录</Button>}>
    <Alert type="warning" showIcon message="恢复码只显示这一次，请安全保存。" />
    <pre className="mfa-recovery-codes">{codes.join('\n')}</pre>
  </Modal>;
}
