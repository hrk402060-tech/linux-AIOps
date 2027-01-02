import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { ConfigProvider } from 'antd';
import { ControlReview } from './ControlPool';

afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });
it('sends only a selected review reference and approved pool, never the start operation', async () => {
  const requests: RequestInit[] = [];
  const workers = [{ name: 'worker1', pool: 'east' }];
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit) => {
    if (init.method === 'POST') {
      expect(path).toBe('/api/v1/execution/control/reviews');
      requests.push(init);
      return Response.json({ id: 'result' }, { status: 202 });
    }
    return Response.json({ workers, jobs: [] });
  }));
  render(<ConfigProvider theme={{ token: { motion: false } }}>
    <ControlReview id="task-one" disabled={false} />
  </ConfigProvider>);
  fireEvent.click(screen.getByRole('button', { name: '分布式核验' }));
  const submit = await screen.findByRole('button', { name: '派发核验' });
  expect(submit).toBeDisabled();
  fireEvent.mouseDown(screen.getByRole('combobox', { name: '受信节点池' }));
  fireEvent.click(await screen.findByText('east · 1 个进程', { selector: '.ant-select-item-option-content' }));
  fireEvent.click(submit);
  await waitFor(() => expect(requests).toHaveLength(1));
  expect(JSON.parse(String(requests[0].body))).toEqual({ task_id: 'task-one', pool: 'east', id: expect.any(String) });
});
