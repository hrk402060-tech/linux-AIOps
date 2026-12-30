import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { reportPage } from './report_page_fixture.mjs';

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const dist = new URL('../frontend/dist/', import.meta.url);
const browser = await chromium.launch({ headless: true, executablePath: process.env.CHROMIUM_PATH });
const page = await browser.newPage({ timezoneId: 'UTC', viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
const origin = 'http://workspace.test/';
const errors = [];
const scan = { id: 'task', name: '离线验收任务', status: 'completed', asset_snapshot: [] };
const report = {
  id: 'report', scan_task_id: scan.id, scan_task_name: scan.name, download_count: 0, status: 'completed',
  asset_snapshot: [], vulnerability_summary: {}, format: 'pdf', created_at: '2026-12-21T16:15:00Z',
};
const pendingRetry = Promise.withResolvers();
const pendingTarget = Promise.withResolvers();
const posts = [];
const logReads = [];
const historyReads = [];
let retries = 0;
let failedReport;

/** @param {URLSearchParams} query */
function auditRows(query) {
  logReads.push(Object.fromEntries(query));
  const entries = [
    { id: 'start', occurred_at: report.created_at, action: 'generated' },
    { id: 'next', occurred_at: '2026-12-22T16:15:00Z', action: 'next-day' },
  ];
  if (report.download_count) entries.push({ id: 'download', occurred_at: report.created_at, action: 'downloaded' });
  const items = entries.filter(row => !query.has('since') || (Date.parse(row.occurred_at) >= Date.parse(query.get('since'))
    && Date.parse(row.occurred_at) <= Date.parse(query.get('until'))))
    .map(row => ({ ...row, source: 'report', operator: 'offline', detail: '验收记录', target: scan.name }));
  return { items, total: items.length };
}

/** @param {import('playwright').Route} route @param {string} pathname */
async function write(route, pathname) {
  if (pathname === '/api/v1/reports') {
    posts.push(route.request().postDataJSON());
    if (posts.length === 1) return route.fulfill({ status: 503, json: { detail: '稍后重试' } });
    failedReport = { ...report, id: 'failed', format: 'docx', status: 'failed', download_count: 0 };
    return route.fulfill({ status: 201, json: failedReport });
  }
  if (pathname === '/api/v1/reports/failed/retry') {
    retries++;
    await pendingRetry.promise;
    return route.fulfill({ status: 200, json: failedReport });
  }
  errors.push(`Unexpected write ${pathname}`);
  return route.abort();
}

/** @param {import('playwright').Route} route @param {URL} url */
async function probeHistory(route, url) {
  const id = url.pathname.split('/').at(-2);
  const offset = Number(url.searchParams.get('offset'));
  historyReads.push(`${id}/${offset}`);
  if (id === 'B') await pendingTarget.promise;
  if (historyReads.length === 2) return route.fulfill({ status: 503, json: { detail: 'private-error' } });
  return route.fulfill({ json: {
    total: id === 'A' ? 35 : 1,
    items: [{ id: 'run', probe_id: id, trace_id: `${id}-${offset}`, checked_at: report.created_at, status: 'healthy',
      latency_ms: 1, config_snapshot: { url: 'http://192.0.2.1/', method: 'GET', expected_status: 200 } }],
  } });
}

/** @param {import('playwright').Route} route */
async function offline(route) {
  const url = new URL(route.request().url());
  const { pathname } = url;
  if (url.origin !== new URL(origin).origin) return route.abort();
  if (route.request().method() !== 'GET') return write(route, pathname);
  if (pathname === '/api/v1/auth/me') return route.fulfill({ json: {
    role: 'admin', id: 'offline', username: 'offline', enabled: true, must_change_password: false,
  } });
  if (pathname === '/api/v1/system/preferences') return route.fulfill({ json: {
    platform_name: '本地验收', display_density: 'comfortable', timezone: 'Asia/Shanghai', default_page: 'dashboard',
  } });
  if (pathname === '/api/v1/audit-log') return route.fulfill({ json: auditRows(url.searchParams) });
  if (pathname === '/api/v1/reports') {
    return route.fulfill({ json: reportPage([report, failedReport].filter(Boolean), url.searchParams) });
  }
  if (pathname === '/api/v1/reports/report/download') {
    report.download_count++;
    return route.fulfill({ contentType: 'application/pdf', body: 'offline download fixture' });
  }
  if (pathname === '/api/v1/scan-tasks') return route.fulfill({ json: [scan] });
  if (pathname === '/api/v1/cmdb/tree') return route.fulfill({ json: { businesses: [] } });
  if (pathname === '/api/v1/probes/policy') return route.fulfill({ json: { allowed_cidrs: [] } });
  if (pathname === '/api/v1/probes') return route.fulfill({ json: {
    total: 2, items: ['A', 'B'].map(id => ({ id, name: `目标 ${id}`, service_name: '验收服务',
      asset_name: '服务器', status: 'active', current_status: 'unobserved', latest_run: null })),
  } });
  if (pathname.endsWith('/runs')) return probeHistory(route, url);
  if (pathname !== '/' && !/^\/assets\/[\w.-]+$/.test(pathname)) {
    if (pathname.startsWith('/api/')) errors.push(`Unexpected read ${pathname}`);
    return route.abort();
  }
  return route.fulfill({ path: fileURLToPath(new URL(pathname === '/' ? 'index.html' : pathname.slice(1), dist)) });
}

async function openAudit() {
  await page.getByLabel('用户菜单').click();
  await page.getByRole('menuitem', { name: '审计日志' }).click();
  await page.getByText('generated', { exact: true }).waitFor();
}

async function openReports() {
  await page.getByRole('navigation', { name: '工作台切换' }).getByRole('button', { name: '安全中心' }).click();
  await page.getByLabel(`下载 ${scan.name}`).waitFor();
}

async function datesAndDownload() {
  await page.goto(`${origin}?page=reports`);
  await page.getByLabel(`下载 ${scan.name}`).waitFor();
  await openAudit();
  await page.locator('.ant-picker-input input').first().click();
  const selected = page.locator('td.ant-picker-cell-in-view[title="2026-12-22"]').first();
  await selected.click();
  await selected.click();
  await page.getByText('next-day', { exact: true }).waitFor({ state: 'hidden' });
  await page.getByText('2026/12/22 00:15:00', { exact: true }).waitFor();
  assert.equal(logReads.at(-1).since, '2026-12-21T16:00:00.000Z');
  assert.equal(logReads.at(-1).until, '2026-12-22T15:59:59.999999Z');
  const before = logReads.length;
  await openReports();
  const file = page.waitForEvent('download');
  await page.getByLabel(`下载 ${scan.name}`).click();
  assert.equal(await (await file).failure(), null);
  await page.locator('.reports-page td').filter({ hasText: /^1$/ }).waitFor();
  await openAudit();
  await page.getByText('downloaded', { exact: true }).waitFor();
  assert.equal(logReads.length, before + 1);
  assert.deepEqual(logReads.at(-1), logReads.at(-2));
  assert.equal(await page.getByText('next-day', { exact: true }).count(), 0);
}

async function createAndRetry() {
  await openReports();
  await page.getByRole('button', { name: '生成报告' }).click();
  const drawer = page.getByRole('dialog');
  await drawer.locator('.ant-select-selector').click();
  await page.locator('.ant-select-item-option').filter({ hasText: scan.name }).click();
  await drawer.getByText('Word').click();
  const submit = drawer.getByRole('button', { name: '生成报告' });
  await submit.click();
  await page.getByText('稍后重试', { exact: true }).waitFor();
  assert.equal(await drawer.getByRole('radio', { name: 'Word' }).isChecked(), true);
  assert.match(await drawer.innerText(), /离线验收任务/);
  await submit.click();
  await page.getByText('报告生成失败', { exact: true }).waitFor();
  assert.deepEqual(posts, Array(2).fill({ scan_task_id: scan.id, format: 'docx' }));
  const retry = page.getByLabel(`重试 ${scan.name}`);
  await retry.click();
  await retry.dispatchEvent('click');
  assert.equal(await retry.isDisabled(), true);
  pendingRetry.resolve();
  await page.getByText('报告重新生成失败', { exact: true }).waitFor();
  assert.equal(retries, 1);
  assert.equal(await page.getByText(/报告已(重新)?生成/).count(), 0);
  assert.equal(await page.locator('td .ant-tag').filter({ hasText: /^失败$/ }).count(), 1);
}

async function history() {
  await page.goto(`${origin}?page=probes`);
  await page.getByLabel('历史 目标 A').click();
  const drawer = page.getByRole('dialog');
  await drawer.getByText('trace: A-0').waitFor();
  await drawer.locator('.ant-pagination-item-2').click();
  await drawer.getByText(/上次成功读取/).waitFor();
  assert.equal(await drawer.locator('.ant-pagination-item-active').innerText(), '1');
  assert.match(await drawer.innerText(), /trace: A-0/);
  assert.doesNotMatch(await drawer.innerText(), /private-error/);
  await drawer.getByRole('button', { name: /重\s*试/ }).click();
  await drawer.getByText('trace: A-10').waitFor();
  assert.equal(await drawer.locator('.ant-pagination-item-active').innerText(), '2');
  await drawer.locator('.ant-drawer-close').click();
  await page.getByLabel('历史 目标 B').click();
  await drawer.locator('.ant-skeleton').waitFor();
  assert.equal(await drawer.locator('.ant-pagination').count(), 0);
  assert.doesNotMatch(await drawer.innerText(), /trace: A/);
  pendingTarget.resolve();
  await drawer.getByText('trace: B-0').waitFor();
  assert.deepEqual(historyReads, ['A/0', 'A/10', 'A/10', 'B/0']);
}

try {
  page.setDefaultTimeout(10_000);
  page.on('pageerror', error => errors.push(error.message));
  await page.clock.setFixedTime(new Date('2026-12-22T06:00:00Z'));
  await page.route('**/*', offline);
  await datesAndDownload();
  await createAndRetry();
  await history();
  assert.deepEqual(errors, []);
  console.log('离线 Chrome 验收通过', { logReads, posts, retries, historyReads });
} finally {
  pendingTarget.resolve();
  pendingRetry.resolve();
  await browser.close();
}
