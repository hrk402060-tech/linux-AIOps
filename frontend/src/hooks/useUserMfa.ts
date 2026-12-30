import { useState } from 'react';
import { Modal } from 'antd';
import {
  confirmOwnMfa, confirmUserMfa, resetUserMfa, setupOwnMfa, setupUserMfa,
  type AuthUser, type MfaSetup,
} from '../api/auth';
import { useDialogTarget } from './useDialogTarget';

interface UserMfaOptions {
  currentUser: AuthUser;
  loadUsers: () => Promise<void>;
  messages: {
    success: (content: string) => void;
    error: (content: string) => void;
  };
  onLogout?: () => void;
  onRecoveryCodes?: (codes: string[]) => void;
}

export function useUserMfa({ currentUser, loadUsers, messages, onLogout, onRecoveryCodes }: UserMfaOptions) {
  const dialog = useDialogTarget();
  const [target, setTarget] = useState<AuthUser | null>(null);
  const [setup, setSetup] = useState<MfaSetup | null>(null);
  const [recoveryCodes, setRecoveryCodes] = useState<string[] | null>(null);
  const [loading, setLoading] = useState(false);
  const close = () => {
    dialog.close();
    setLoading(false);
    setTarget(null);
    setSetup(null);
    setRecoveryCodes(null);
  };
  const open = async (user: AuthUser) => {
    const session = dialog.open(user.id);
    setTarget(user);
    setSetup(null);
    setRecoveryCodes(null);
    setLoading(true);
    try {
      const result = await (user.id === currentUser.id ? setupOwnMfa() : setupUserMfa(user.id));
      if (session.current()) setSetup(result);
    } catch (error) {
      if (!session.current()) return;
      close();
      messages.error(error instanceof Error ? error.message : 'MFA 设置失败');
    } finally { if (session.current()) setLoading(false); }
  };
  const confirm = async ({ code }: { code: string }) => {
    if (!target || !setup || loading) return;
    const session = dialog.startSave(target.id);
    if (!session) return;
    setLoading(true);
    try {
      const result = await (target.id === currentUser.id ? confirmOwnMfa(code) : confirmUserMfa(target.id, code));
      if (!session.current()) return;
      setSetup(null);
      if (target.id === currentUser.id && onRecoveryCodes) {
        onRecoveryCodes(result.recovery_codes);
        return;
      }
      setRecoveryCodes(result.recovery_codes);
      messages.success('MFA 已启用');
      await loadUsers();
    } catch (error) {
      if (session.current()) messages.error(error instanceof Error ? error.message : 'MFA 验证失败');
    } finally {
      session.saving = false;
      if (session.current()) setLoading(false);
    }
  };
  const reset = (user: AuthUser) => {
    Modal.confirm({
      title: `重置 ${user.username} 的 MFA？`,
      content: `重置后原恢复码、登录会话和 SSH 连接立即失效；启用强制 MFA 时，用户下次登录需重新扫码绑定。${user.id === currentUser.id ? '当前账号也将退出登录。' : ''}`,
      okText: '确认重置', cancelText: '取消',
      onOk: async () => {
        try {
          await resetUserMfa(user.id);
          messages.success('MFA 已重置');
          if (user.id === currentUser.id) {
            if (onLogout) onLogout();
            else window.dispatchEvent(new Event('sentinel:session-expired'));
          } else await loadUsers();
        } catch (error) { messages.error(error instanceof Error ? error.message : 'MFA 重置失败'); }
      },
    });
  };
  return { target, setup, recoveryCodes, loading, close, open, confirm, reset };
}
