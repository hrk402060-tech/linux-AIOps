import { ShieldCheck } from 'lucide-react';

/** Shared product mark used by the login screen and the console shell. */
export function BrandMark({ size = 20 }: { size?: number }) {
  return <span className="sentinel-mark" aria-hidden="true"><ShieldCheck size={size} strokeWidth={2.2} /></span>;
}
