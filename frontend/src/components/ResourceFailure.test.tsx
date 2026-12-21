import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { applyPlatformPreferences, defaultPlatformPreferences } from '../utils/platformPreferences';
import { ResourceFailure } from './ResourceFailure';

const updatedAt = Date.parse('2026-12-12T22:15:41.000Z');
const error = new Error('网络不可达');

afterEach(() => applyPlatformPreferences(defaultPlatformPreferences));

it('identifies the retained read in the platform timezone and leaves the error and retry available', () => {
  applyPlatformPreferences({ ...defaultPlatformPreferences, timezone: 'UTC' });
  const refresh = vi.fn().mockResolvedValue(undefined);
  const { rerender } = render(<ResourceFailure title="资产列表" error={error} retained updatedAt={updatedAt} refresh={refresh} />);
  expect(screen.getByText('资产列表刷新失败，已保留上次数据')).toBeVisible();
  expect(screen.getByText('网络不可达')).toBeVisible();
  const stamp = screen.getByText(/上次成功读取/);
  expect(stamp).toHaveAttribute('datetime', '2026-12-12T22:15:41.000Z');
  expect(stamp).toHaveTextContent(new Date(updatedAt).toLocaleString('zh-CN', { timeZone: 'UTC' }));
  fireEvent.click(screen.getByRole('button', { name: /重\s*试/ }));
  expect(refresh).toHaveBeenCalledOnce();
  rerender(<ResourceFailure title="资产列表" error={null} retained updatedAt={updatedAt} refresh={refresh} />);
  expect(screen.queryByRole('alert')).toBeNull();
});

it.each([
  { retained: false, updatedAt },
  { retained: true, updatedAt: 0 },
  { retained: true, updatedAt: NaN },
])('does not present an unavailable result or invalid timestamp as a retained read: %j', props => {
  render(<ResourceFailure title="资产列表" error={error} refresh={vi.fn()} {...props} />);
  expect(screen.queryByText(/上次成功读取/)).toBeNull();
  expect(screen.getByText('网络不可达')).toBeVisible();
});
