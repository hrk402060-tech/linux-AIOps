import { useEffect, useRef, useState } from 'react';
import { invalidateResources, resourceGeneration } from '../hooks/resourceStore';

type Method = 'GET' | 'POST' | 'PATCH' | 'PUT';
type Path = `auth/${string}` | `system/${string}` | `cmdb/${string}` | `audit-log?${string}`;
export function read<T>(path: Path) {
  return (signal: AbortSignal) => request<T>(path, 'GET', undefined, signal);
}

const errors: Record<number, string> = {
  401: '登录信息不正确或会话已过期', 403: '当前账号无权执行此操作', 404: '记录不存在，请刷新',
  409: '操作冲突，请刷新后重试', 412: '版本已变化，请刷新后核对', 422: '请检查填写内容',
  429: '操作过于频繁，请稍后重试',
};
export async function request<T>(path: Path, method: Method, body?: object, signal?: AbortSignal, revision?: string): Promise<T> {
  const generation = resourceGeneration();
  const timeout = AbortSignal.timeout(15_000);
  const response = await fetch(`/api/v1/${path}`, {
    method, credentials: 'same-origin', cache: 'no-store',
    headers: { ...(body && { 'Content-Type': 'application/json' }), ...(revision && { 'If-Match': revision }) },
    body: body && JSON.stringify(body), signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
  });
  const result = response.status === 204 ? undefined : await response.json().catch(() => null);
  if (generation !== resourceGeneration() || signal?.aborted) throw new DOMException('已取消', 'AbortError');
  if (!response.ok) {
    const { status } = response;
    if (status === 401 && path !== 'auth/login') window.dispatchEvent(new Event('sentinel:session-expired'));
    const detail = typeof result?.detail === 'string' && /[\u4e00-\u9fff]/.test(result.detail) ? result.detail : '';
    throw Object.assign(new Error(detail || errors[status] || '管理服务暂不可用，请稍后重试'), { status });
  }
  if (result === null) throw new Error('服务返回内容无效，请刷新确认');
  if (method !== 'GET') {
    const domain = path.split(/[/?]/)[0];
    invalidateResources([domain, 'audit-log']);
  }
  return result as T;
}

export function useSubmit() {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const controller = useRef<AbortController>();
  useEffect(() => () => { controller.current?.abort(); }, []);
  async function submit<T>(write: (signal: AbortSignal) => Promise<T>, success: (value: T) => void,
    conflict?: () => void): Promise<void> {
    if (controller.current) return;
    const current = controller.current = new AbortController();
    const scope = resourceGeneration();
    const valid = () => !current.signal.aborted && resourceGeneration() === scope;
    setPending(true); setError('');
    try {
      const result = await write(current.signal);
      if (valid()) success(result);
    } catch (cause) {
      if (!valid()) return;
      if (cause instanceof Error && 'status' in cause && [409, 412].includes(Number(cause.status))) conflict?.();
      setError(cause instanceof Error && /[\u4e00-\u9fff]/.test(cause.message)
        ? cause.message : '未能确认操作结果，请刷新后核对');
    } finally {
      controller.current = undefined;
      if (!current.signal.aborted) setPending(false);
    }
  }
  return { pending, error, submit };
}
