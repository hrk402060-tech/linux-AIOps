import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { reportPage } from './report_page_fixture.mjs';

const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_MODULE || 'playwright');
const dist = new URL('../frontend/dist/', import.meta.url);
const origin = 'http://workspace.test';
const timestamp = '2026-11-20T02:21:26Z';
const incident = {
  id: 'case', title: 'Test incident', asset_id: 'a', asset_name: 'Server', description: 'Test',
  severity: 'high', status: 'open', alert_id: null, created_at: timestamp,
};
const cluster = {
  id: 'cluster', name: 'Test cluster', lifecycle: 'active', revision: 1, collection_interval_seconds: 60,
  connection_status: 'connected', authorization_status: 'verified', last_tested_at: timestamp,
  last_success_at: timestamp, collection_state: 'failed', collection_finished_at: '2026-12-30T03:01:00Z',
};
/** @param {number} id */
const report = id => ({
  id: `r${id}`, scan_task_name: `Report ${id}`, format: 'pdf', file_name: `report-${id}.pdf`,
  status: 'completed', asset_snapshot: [], vulnerability_summary: {}, audit_history: [],
  created_at: timestamp, completed_at: timestamp, download_count: 0,
});

/**
 * @typedef {import('playwright').Page} Page
 * @typedef {{ rows: ReturnType<typeof report>[], detailReads: number, errors: string[],
 *   release?: () => Promise<void> }} TestState
 */

/** @param {Page} page @param {TestState} state */
async function installMocks(page, state) {
  await page.route('**/*', async route => {
    const req = route.request();
    const url = new URL(req.url());
    const path = url.pathname;
    const reply = (json, status = 200) => route.fulfill({ json, status });
    if (url.origin !== origin || req.method() !== 'GET') {
      state.errors.push(`${req.method()} ${path}`);
      return route.abort();
    }
    if (path === '/' || /^\/assets\/[\w.-]+$/.test(path)) {
      return route.fulfill({ path: fileURLToPath(new URL(path === '/' ? 'index.html' : path.slice(1), dist)) });
    }
    if (path.endsWith('/auth/me')) return reply({
      id: 'admin', username: 'admin', role: 'admin', enabled: true, must_change_password: false,
    });
    if (path.endsWith('/system/preferences')) return reply({
      platform_name: 'Offline', timezone: 'Asia/Shanghai', display_density: 'comfortable', default_page: 'incidents',
    });
    if (path === '/api/v1/assets') {
      const items = [{ id: 'a', name: 'Server', host: '192.0.2.1', labels: [], status: 'online',
        environment: 'production', os_family: 'ubuntu', lifecycle_status: 'enabled' }];
      return reply(url.searchParams.has('limit')
        ? { items, total: 1, metrics: { total: 1, online: 1, production: 1, unknown: 0 } }
        : items);
    }
    if (path.endsWith('/incidents')) return reply({ items: [incident], total: 1 });
    if (path.endsWith('/incidents/case/timeline')) return reply([]);
    if (path.endsWith('/incidents/case')) {
      if (++state.detailReads === 2) {
        state.release = () => reply({ detail: 'Offline test' }, 503);
        return;
      }
      return reply(incident);
    }
    if (path.endsWith('/reports')) {
      if (url.searchParams.get('q') === 'SECOND') return reply({ detail: 'Offline search' }, 503);
      return reply(reportPage(state.rows, url.searchParams));
    }
    if (path.endsWith('/reports/r10')) return reply(report(10));
    if (path.endsWith('/clusters')) return reply({ items: [cluster], total: 1 });
    if (path.endsWith('/cluster/overview')) return reply({
      cluster_id: cluster.id, collection_state: 'failed', collection_finished_at: cluster.collection_finished_at,
      run_id: 'latest', snapshot_run_id: 'older', freshness: 'stale', observed_at: timestamp,
      resources: { nodes: { state: 'complete', total: 1 } }, counts: { nodes: 1 }, warnings: [],
      metrics: { source: 'metrics.k8s.io', state: 'complete', cpu_percent: 96, memory_percent: 93,
        covered_nodes: 1, total_nodes: 1, sample_time: timestamp },
      errors: [{ resource: 'nodes', code: 'network_error', message: 'do-not-render' }],
    });
    return reply([]);
  });
}

/** @param {Page} page @param {TestState} state */
async function checkDraft(page, state) {
  await page.goto(`${origin}/?page=incidents`);
  await page.getByLabel('查看 Test incident 详情').click();
  await page.getByRole('button', { name: '新建工单' }).click();
  const title = page.getByLabel('工单标题');
  const description = page.getByLabel('处理要求');
  const confirm = page.getByRole('button', { name: '创建工单' });
  await title.fill('Unsubmitted title');
  await description.fill('Unsubmitted requirements');
  const renewal = page.waitForRequest(req => req.url().endsWith('/incidents/case'));
  await page.clock.fastForward(55_000);
  await renewal;
  await page.clock.fastForward(6_000);
  assert.equal(await title.inputValue(), 'Unsubmitted title');
  assert.equal(await confirm.isDisabled(), true);
  assert.ok(state.release);
  await state.release();
  const dialog = page.getByRole('dialog', { name: '新建工单' });
  await dialog.getByRole('button', { name: /重\s*试/ }).click();
  await dialog.locator('button.ant-btn-primary:enabled').waitFor();
  assert.equal(await description.inputValue(), 'Unsubmitted requirements');
  assert.equal(await confirm.isEnabled(), true);
  assert.equal(state.detailReads, 3);
}

/** @param {Page} page @param {TestState} state */
async function checkReports(page, state) {
  await page.goto(`${origin}/?page=reports`);
  const preview = page.getByLabel('预览 Report 10', { exact: true });
  await preview.waitFor();
  const search = page.getByPlaceholder('搜索任务、资产名或 IP');
  await search.fill('SECOND');
  await page.locator('.reports-page .ant-alert').first().waitFor();
  assert.equal(await search.isVisible(), true);
  await search.clear();
  await preview.click();
  const drawer = page.getByRole('dialog', { name: '报告预览' });
  await drawer.getByText('report-10.pdf').waitFor();
  state.rows.unshift(report(0));
  await page.clock.fastForward(31_000);
  await page.locator('tr[data-row-key="r0"]').waitFor();
  assert.equal(await preview.count(), 0);
  assert.equal(await drawer.getByText('report-10.pdf').isVisible(), true);
  await drawer.locator('.ant-drawer-close').click();
  await drawer.waitFor({ state: 'hidden' });
  await page.locator('.reports-page .ant-pagination-item-2').click();
  await preview.waitFor();
  assert.equal(await drawer.isVisible(), false);
}

/** @param {Page} page @param {number} width */
async function checkCluster(page, width) {
  await page.goto(`${origin}/?page=assets`);
  if (width < 900) await page.getByRole('button', { name: '打开导航' }).click();
  await page.getByRole('menuitem', { name: /Kubernetes 管理/ }).click();
  await page.getByText(/节点：网络连接失败/).waitFor();
  const view = page.locator('.k8s-overview');
  assert.match(await view.innerText(), /失败时间/);
  assert.match(await view.innerText(), /指标已过期/);
  assert.doesNotMatch(await view.innerText(), /do-not-render|96\.0%|93\.0%/);
  await page.getByRole('tab', { name: '集群接入' }).click();
  const row = page.locator('tr[data-row-key="cluster"]');
  await row.getByText('采集失败').waitFor();
  assert.match(await row.innerText(), /测试通过/);
  assert.doesNotMatch(await row.innerText(), /已连接/);
}

const browser = await chromium.launch({ headless: true, executablePath: process.env.CHROMIUM_PATH });
try {
  const widths = process.argv.includes('--desktop-only') ? [1440] : [1440, 390];
  for (const width of widths) {
    const page = await browser.newPage({
      viewport: { width, height: 900 }, timezoneId: 'America/New_York', serviceWorkers: 'block',
    });
    const state = { rows: Array.from({ length: 11 }, (_, i) => report(i + 1)), detailReads: 0, errors: [] };
    page.setDefaultTimeout(10_000);
    page.on('pageerror', error => state.errors.push(error.message));
    await page.clock.install();
    await installMocks(page, state);
    await checkDraft(page, state);
    await checkReports(page, state);
    await checkCluster(page, width);
    assert.deepEqual(state.errors, []);
    console.log(width, 'draft renewal, report search & preview, failed cluster and stale metrics passed');
    await page.close();
  }
} finally {
  await browser.close();
}
