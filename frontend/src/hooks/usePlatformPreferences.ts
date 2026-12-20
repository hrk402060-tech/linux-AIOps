import { useEffect, useLayoutEffect, useRef } from 'react';
import { getPlatformPreferences } from '../api/system';
import type { PageKey } from '../App';
import { requestedPlatformPage } from '../utils/userDocsNavigation';
import { applyPlatformPreferences, defaultPlatformPreferences } from '../utils/platformPreferences';
import { invalidateResources } from './resourceStore';
import { useResource } from './useResource';

function canUseDefaultPage(userId: string): boolean {
  if (requestedPlatformPage()) return false;
  try {
    const memory = JSON.parse(localStorage.getItem(`sentinel_navigation:${userId}`) ?? '{}') as { activePage?: string };
    return !memory.activePage;
  } catch (cause) {
    console.warn(cause instanceof Error ? cause.message : '导航偏好不可用');
    return false;
  }
}

export function usePlatformPreferences(userId: string, selectedPage: PageKey, onNavigate: (page: PageKey) => void) {
  const { data, error } = useResource(['platform-preferences', userId], getPlatformPreferences, { staleMs: 60_000 });
  const pendingDefault = useRef(false);
  useLayoutEffect(() => {
    pendingDefault.current = canUseDefaultPage(userId);
    const changed = () => {
      pendingDefault.current = false;
      invalidateResources(['platform-preferences']);
    };
    window.addEventListener('sentinel:preferences-changed', changed);
    return () => window.removeEventListener('sentinel:preferences-changed', changed);
  }, [userId]);

  useLayoutEffect(() => {
    if (selectedPage !== 'dashboard' || error) pendingDefault.current = false;
    if (!pendingDefault.current || data) return;
    const stop = () => { pendingDefault.current = false; };
    const events = ['pointerdown', 'keydown', 'wheel', 'touchstart'];
    for (const event of events) window.addEventListener(event, stop, { passive: true });
    return () => { for (const event of events) window.removeEventListener(event, stop); };
  }, [userId, selectedPage, data, error]);

  useEffect(() => {
    if (!data || !pendingDefault.current) return;
    pendingDefault.current = false;
    if (data.default_page !== selectedPage && !requestedPlatformPage()) onNavigate(data.default_page);
  }, [data, selectedPage, onNavigate]);

  useEffect(() => {
    if (data) applyPlatformPreferences(data);
    if (error) console.warn(error.message);
  }, [data, error]);
  return data ?? defaultPlatformPreferences;
}
