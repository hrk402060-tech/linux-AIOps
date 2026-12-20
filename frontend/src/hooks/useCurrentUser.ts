import { useCallback, useEffect, useRef, useState } from 'react';
import { getCurrentUser, type AuthUser } from '../api/auth';
import { resetResources } from './resourceStore';
import { permissionScope } from '../utils/pageAccess';

const REFRESH_INTERVAL_MS = 30_000;

function changed(previous: AuthUser, next: AuthUser): boolean {
  return previous.id !== next.id
    || (previous.access_revision ?? 0) !== (next.access_revision ?? 0)
    || previous.role !== next.role
    || permissionScope(previous) !== permissionScope(next)
    || previous.enabled !== next.enabled
    || previous.asset_scope !== next.asset_scope
    || previous.must_change_password !== next.must_change_password;
}

export function useCurrentUser(onScopeReset: () => void = () => undefined) {
  const [currentUser, setCurrentUserState] = useState<AuthUser | null>(null);
  const [authLoading, setAuthLoading] = useState(true);
  const mounted = useRef(true);
  const userRef = useRef<AuthUser | null>(null);
  const confirmedAt = useRef(0);
  const pending = useRef<AbortController | null>(null);
  const resetRef = useRef(onScopeReset);
  resetRef.current = onScopeReset;

  const applyUser = useCallback((next: AuthUser | null) => {
    if (!mounted.current) return;
    const previous = userRef.current;
    if (next && !next.enabled) next = null;
    confirmedAt.current = Date.now();
    const scopeChanged = !previous || !next || changed(previous, next);
    if (scopeChanged) resetResources();
    userRef.current = next;
    if (previous && scopeChanged) resetRef.current();
    setCurrentUserState(next);
  }, []);

  const cancelCheck = useCallback(() => {
    pending.current?.abort();
    pending.current = null;
  }, []);

  const refresh = useCallback(async (initial = false) => {
    if (!mounted.current || pending.current || (!initial && (!userRef.current || document.hidden))) return;
    const controller = new AbortController();
    pending.current = controller;
    try {
      const next = await getCurrentUser(controller.signal);
      if (pending.current === controller) applyUser(next);
    } catch (cause) {
      const transient = cause instanceof TypeError || (cause instanceof Error
        && (cause.name === 'TimeoutError' || ('status' in cause && Number(cause.status) >= 500)));
      if (pending.current === controller && (initial || !transient || Date.now() - confirmedAt.current >= 60_000)) {
        applyUser(null);
      }
    } finally {
      if (pending.current === controller) {
        pending.current = null;
        if (initial) setAuthLoading(false);
      }
    }
  }, [applyUser]);

  useEffect(() => {
    resetResources();
    mounted.current = true;
    void refresh(true);
    const expire = () => {
      cancelCheck();
      userRef.current = null;
      setCurrentUserState(null);
      setAuthLoading(false);
      resetRef.current();
    };
    const onFocus = () => { void refresh(); };
    document.addEventListener('visibilitychange', onFocus);
    window.addEventListener('sentinel:session-expired', expire);
    window.addEventListener('focus', onFocus);
    window.addEventListener('online', onFocus);
    const timer = window.setInterval(onFocus, REFRESH_INTERVAL_MS);
    return () => {
      resetResources();
      mounted.current = false;
      cancelCheck();
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', onFocus);
      window.removeEventListener('sentinel:session-expired', expire);
      window.removeEventListener('focus', onFocus);
      window.removeEventListener('online', onFocus);
    };
  }, [cancelCheck, refresh]);

  const setCurrentUser = useCallback((next: AuthUser | null) => {
    cancelCheck();
    applyUser(next);
    setAuthLoading(false);
  }, [applyUser, cancelCheck]);

  return { currentUser, authLoading, setCurrentUser };
}
