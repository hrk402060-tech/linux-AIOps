import { DashboardPreviewPage } from './DashboardPreviewPage';
import type { PageKey } from '../App';

export function DashboardPage({
  onNavigate, canNavigate,
}: {
  onNavigate: (page: PageKey) => void;
  canNavigate?: (page: PageKey) => boolean;
}) {
  return <DashboardPreviewPage
    onNavigate={onNavigate}
    canNavigate={canNavigate}
  />;
}
