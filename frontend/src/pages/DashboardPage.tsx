import { DashboardPreviewPage } from './DashboardPreviewPage';
import type { ComponentProps } from 'react';

export function DashboardPage(props: ComponentProps<typeof DashboardPreviewPage>) {
  return <DashboardPreviewPage {...props} />;
}
