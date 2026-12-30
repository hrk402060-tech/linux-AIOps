import type { Asset, AssetEnvironment, AssetStatus, OsFamily } from '../types/asset';

export const osOptions: { value: OsFamily; label: string }[] = [
  { value: 'auto', label: '自动识别' }, { value: 'openeuler', label: 'openEuler' },
  { value: 'kylin', label: '麒麟 Linux' }, { value: 'uos', label: '统信 UOS' },
  { value: 'anolis', label: '龙蜥 Anolis OS' }, { value: 'ubuntu', label: 'Ubuntu' },
  { value: 'debian', label: 'Debian' }, { value: 'rhel', label: 'Red Hat Enterprise Linux' },
  { value: 'centos', label: 'CentOS' }, { value: 'rocky', label: 'Rocky Linux' },
  { value: 'almalinux', label: 'AlmaLinux' }, { value: 'other', label: '其他 Linux' },
];

export const osLabels = Object.fromEntries(osOptions.map(({ value, label }) => [value, label])) as Record<OsFamily, string>;
export const environmentLabels: Record<AssetEnvironment, string> = { production: '生产', staging: '预发布', test: '测试', development: '开发', other: '其他' };
export const statusLabels: Record<AssetStatus, string> = { unknown: '待检查', online: '在线', offline: '离线' };

export function assetCheckState(asset: Asset): { status: AssetStatus; label: string } {
  const { status, check_message: reason } = asset;
  // Older records marked every SSH failure offline, including auth errors.
  if (status !== 'online' && reason) {
    if (reason.includes('认证失败')) return { status: 'unknown', label: '认证失败' };
    if (/未配置.*凭据/.test(reason)) return { status: 'unknown', label: '未配凭据' };
    if (reason.includes('凭据')) return { status: 'unknown', label: '凭据异常' };
    if (status === 'unknown') return { status: 'unknown', label: '状态未知' };
  }
  return { status, label: statusLabels[status] };
}

