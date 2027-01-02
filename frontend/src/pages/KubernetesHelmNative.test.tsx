import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { KubernetesOperationsPage } from './KubernetesOperationsPage';

const cluster = { id: 'native', name: '甲集群', revision: 4, lifecycle: 'active' };
const source = { id: 'portal', namespace: 'payments', release: 'portal', chart: 'portal', writable: true,
  versions: [{ version: '1.0.0', source: 'local', digest: 'sha256:a' },
    { version: '2.0.0', source: 'repository', digest: 'sha256:b' }] };
const root = '/api/v1/kubernetes/clusters/native/helm-native';
const reply = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status });
const posts: { url: string; body: Record<string, unknown> }[] = [];
let catalog: typeof source[];
let read: () => Promise<Response>;
let orders: object[];

beforeEach(() => {
  catalog = [source];
  orders = [];
  posts.length = 0;
  read = async () => reply({ history: [] });
  vi.stubGlobal('fetch', async (url: string, init: RequestInit) => {
    if (init.method === 'POST') {
      posts.push({ url, body: JSON.parse(String(init.body)) });
      return reply({ digest: 'review-1', resources: [{ kind: 'ConfigMap', name: 'portal-map' }], version: '1.0.0',
        mode: 'install', namespace: source.namespace, release: source.release, chart: source.chart, current_revision: 0 });
    }
    if (url === root) return reply({ items: catalog });
    if (url === `${root}/portal`) return read();
    if (url === `${root}/other`) return reply({ history: [{ revision: 7, status: 'deployed', version: '2.0.0' }] });
    if (url.startsWith(`${root}/requests?`)) return reply({ items: orders, total: orders.length });
    if (url.includes('/clusters?')) return reply({ items: [cluster], total: 1 });
    return reply({ items: [], total: 0 });
  });
});

it('切换发布时不接收迟到状态', async () => {
  catalog.push({ ...source, id: 'other', release: 'warehouse' });
  let finish!: (value: Response) => void;
  read = () => new Promise(resolve => { finish = resolve; });
  await show();
  await choose('Helm 发布目标', /payments\/portal/);
  await waitFor(() => expect(finish).toBeDefined());
  await choose('Helm 发布目标', /payments\/warehouse/);
  expect(await screen.findByText(/修订 7/)).toBeVisible();
  await act(async () => { finish(reply({ history: [] })); });
  expect(screen.queryByText('尚未安装')).toBeNull();
  expect(screen.getByText(/修订 7/)).toBeVisible();
  expect(posts).toHaveLength(0);
});

it('卸载前手动输入完整命名空间和发布名', async () => {
  orders = [{ id: 'test-id', requested_by: 'admin', created_at: new Date().toISOString(), status: 'approved',
    can_execute: true, expires_at: new Date().toISOString(),
    plan: { ...source, mode: 'uninstall', version: '1.0.0', resources: [], current_revision: 1 } }];
  await show();
  fireEvent.click(await screen.findByRole('button', { name: /卸载.*portal/ }));
  const execute = screen.getByRole('button', { name: '确认卸载' });
  expect(execute).toBeDisabled();
  const input = screen.getByLabelText('输入 payments/portal 确认卸载');
  fireEvent.change(input, { target: { value: 'other/portal' } });
  expect(execute).toBeDisabled();
  expect(posts).toHaveLength(0);
  fireEvent.change(input, { target: { value: 'payments/portal' } });
  fireEvent.click(execute);
  await waitFor(() => expect(posts).toEqual([
    { url: `${root}/requests/test-id/execute`, body: { confirmation: 'payments/portal' } },
  ]));
});
afterEach(() => vi.unstubAllGlobals());

async function show() {
  render(<KubernetesOperationsPage initialCluster={cluster} onPreflight={() => undefined} />);
  fireEvent.click(await screen.findByRole('button', { name: 'Helm Chart 管理' }));
}

async function choose(label: string, text: RegExp) {
  fireEvent.mouseDown(await screen.findByRole('combobox', { name: label }));
  fireEvent.click((await screen.findAllByText(text)).at(-1)!);
}

it('未配置目录时不出现可执行动作', async () => {
  catalog = [];
  await show();
  expect(await screen.findByText(/尚未配置受信 Chart/)).toBeVisible();
  expect(screen.queryByText('预检清单')).toBeNull();
  expect(posts).toHaveLength(0);
});

it('先预检本地或仓库版本，修改 values 立即使原确认失效', async () => {
  await show();
  await choose('Helm 发布目标', /payments\/portal/);
  await choose('Chart 版本', /1\.0\.0/);
  const values = await screen.findByLabelText('自定义 values');
  fireEvent.change(values, { target: { value: 'color: blue' } });
  fireEvent.click(screen.getByRole('button', { name: '预检清单' }));
  expect(await screen.findByText(/portal-map/)).toBeVisible();
  expect(posts).toEqual([{ url: `${root}/preview`, body: {
    mode: 'install', version: '1.0.0', values: 'color: blue', expected_revision: 4, target: 'portal',
  } }]);
  expect(screen.getByText('提交 Helm 申请')).toBeVisible();
  fireEvent.change(values, { target: { value: 'color: green' } });
  expect(screen.queryByText('提交 Helm 申请')).toBeNull();
});

it('读取失败不误报未安装，重试后显示修订历史', async () => {
  read = async () => reply({}, 503);
  await show();
  await choose('Helm 发布目标', /payments\/portal/);
  expect(await screen.findByText(/Helm 发布状态读取失败/)).toBeVisible();
  expect(screen.queryByText('预检清单')).toBeNull();
  read = async () => reply({ history: [{ revision: 8, status: 'deployed', version: '1.0.0' }] });
  fireEvent.click(screen.getByRole('button', { name: /重\s*试/ }));
  await waitFor(() => expect(screen.getByText(/修订 8/)).toBeVisible());
  expect(posts).toHaveLength(0);
});
