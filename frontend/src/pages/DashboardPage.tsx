import { DashboardPreviewPage } from './DashboardPreviewPage';
import type { PageKey } from '../App';

export function DashboardPage({
  onNavigate, canNavigate, onViewFindings, onOpenTerminal,
}: {
  onNavigate: (page: PageKey) => void;
  canNavigate?: (page: PageKey, action?: 'read' | 'write') => boolean;
  onViewFindings?: (assetId: string) => void;
  onOpenTerminal?: (assetId: string) => void;
}) {
  return <DashboardPreviewPage
    onNavigate={onNavigate}
    canNavigate={canNavigate}
    onViewFindings={onViewFindings}
    onOpenTerminal={onOpenTerminal}
  />;
}
