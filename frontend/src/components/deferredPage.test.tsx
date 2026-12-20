import { act, fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { deferredPage } from './deferredPage';

it('renders a local page shell immediately and retries a failed code download without navigating away', async () => {
  const content = ({ text }: { text: string }) => <p>{text}</p>;
  let reject!: (e: Error) => void;
  const source = vi.fn<() => Promise<typeof content>>()
    .mockImplementationOnce(() => new Promise((_, fail) => { reject = fail; }))
    .mockResolvedValue(content);
  const Page = deferredPage('测试模块', source);
  expect(source).not.toHaveBeenCalled();
  render(<><nav>菜单</nav><Page text="内容" /></>);
  expect(screen.getByRole('heading', { name: '测试模块' })).toBeVisible();
  await act(async () => reject(new Error('network')));
  expect(screen.getByRole('navigation')).toBeVisible();
  fireEvent.click(await screen.findByRole('button', { name: /重\s*试/ }));
  expect(await screen.findByText('内容')).toBeVisible();
  expect(source).toHaveBeenCalledTimes(2);
});

it('keeps a way back when the settings module itself is stalled', () => {
  const onBack = vi.fn();
  const Page = deferredPage<{ onBack: () => void }>('系统设置', () => new Promise(() => undefined));
  render(<Page onBack={onBack} />);
  fireEvent.click(screen.getByRole('button', { name: '返回工作台' }));
  expect(onBack).toHaveBeenCalledOnce();
});
