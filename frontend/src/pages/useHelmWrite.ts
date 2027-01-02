import { useEffect, useRef, useState } from 'react';
import { ApiError } from '../api/client';
import { changeHelm } from '../api/kubernetesHelmNative';
import { denyResource, invalidateResources, resourceGeneration } from '../hooks/resourceStore';

type Notice = { type: 'warning' | 'error' | 'success'; text: string };
export type Send = <T>(suffix: string, payload: object, success?: string) => Promise<T | undefined>;

export function useHelmWrite(id: string) {
  const active = useRef<AbortController>();
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<Notice>();
  useEffect(() => () => active.current?.abort(), []);
  const send: Send = async <T>(suffix: string, payload: object, success?: string) => {
    if (active.current) return;
    const controller = new AbortController();
    active.current = controller;
    const generation = resourceGeneration();
    const current = () => !controller.signal.aborted && generation === resourceGeneration();
    setBusy(true);
    setNotice(undefined);
    try {
      const result = await changeHelm<T>(id, suffix, payload, controller.signal);
      if (!current()) return;
      if (success) setNotice({ type: 'success', text: success });
      if (suffix !== '/preview') invalidateResources(['kubernetes']);
      return result;
    } catch (error) {
      if (!current()) return;
      if (error instanceof ApiError && [401, 403].includes(error.status)) denyResource('kubernetes', error);
      else if (error instanceof ApiError && error.status < 500) {
        setNotice({ type: 'error', text: error.status === 409 && error.code ? error.code : error.message });
      } else setNotice({ type: 'warning', text: suffix === '/preview'
        ? '预检未完成，请稍后重试' : '结果尚未确认，请刷新原工单核对，不要重复执行。' });
      if (suffix !== '/preview') invalidateResources(['kubernetes']);
    } finally {
      active.current = undefined;
      if (current()) setBusy(false);
    }
  };
  return { send, busy, notice };
}
