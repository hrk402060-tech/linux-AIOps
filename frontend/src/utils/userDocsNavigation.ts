import type { PageKey } from '../App';
import { userDocs } from '../components/user-docs';

const platformBaseHref = () => `${window.location.origin}${window.location.pathname}`;

export function userDocsHref(): string {
  return `${platformBaseHref()}?view=docs`;
}

export function platformPageHref(page?: PageKey): string {
  return page ? `${platformBaseHref()}?${new URLSearchParams({ page })}` : platformBaseHref();
}

function linkedPage(value: string | null): PageKey | null {
  if (value === 'settings' || value === 'user-security' || value === 'user-authorization' || value === 'security-settings') return value;
  return userDocs.find((entry) => entry.page === value)?.page ?? null;
}

function isWorkspaceLink(params: URLSearchParams): boolean {
  return params.has('page') && params.get('view') !== 'docs' && !params.has('terminal_asset');
}

export function requestedPlatformPage(): PageKey | null {
  const params = new URLSearchParams(window.location.search);
  if (params.get('view') === 'dashboard-preview' && !params.has('terminal_asset')) return 'dashboard';
  return isWorkspaceLink(params) ? linkedPage(params.get('page')) : null;
}

export function updateRequestedPlatformPage(page?: PageKey): void {
  const url = new URL(window.location.href);
  if (!isWorkspaceLink(url.searchParams)) return;
  // Ordinary workspace tabs continue to use the user's navigation memory.
  if (page && linkedPage(page)) url.searchParams.set('page', page);
  else url.searchParams.delete('page');
  if (url.href !== window.location.href) window.history.replaceState(window.history.state, '', url);
}

export function openDocumentedPage(page: PageKey): void {
  const link = document.createElement('a');
  link.href = platformPageHref(page);
  link.target = '_blank';
  link.rel = 'noopener noreferrer';
  link.hidden = true;
  document.body.append(link);
  try {
    link.click();
  } finally {
    link.remove();
  }
}
