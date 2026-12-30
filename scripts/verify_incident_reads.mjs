import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { reportPage } from './report_page_fixture.mjs';

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const dist = new URL('../frontend/dist/', import.meta.url);
const browser = await chromium.launch({ headless: true, executablePath: process.env.CHROMIUM_PATH });
const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
const errors = [];
const origin = 'http://workspace.test/';
const created_at = '2026-01-01T00:00:00Z';
const incidents = ['Alpha', 'Beta'].map(title => ({
  id: title, title, created_at, asset_id: title, asset_name: title, severity: 'high',
  operator: 'offline', status: 'open', description: '原始描述', alert_id: null,
}));
const reports = Array.from({ length: 23 }, (_, index) => ({
  id: `report-${index}`, scan_task_name: `${index < 12 ? '生产' : '测试'}扫描 ${index + 1}`,
  created_at, asset_snapshot: [], vulnerability_summary: {}, format: 'pdf', status: 'completed',
}));
const reads = { alpha: 0, beta: 0, detail: 0, tickets: 0 };
const delayed = Promise.withResolvers();

/** @param {string} id @param {string} note */
function rows(id, note) {
  return [{ incident_id: id, status: 'open', operator: 'offline', note, created_at }];
}

/** @param {import('playwright').Route} route */
async function offline(route) {
  const { pathname, searchParams } = new URL(route.request().url());
  if (route.request().method() !== 'GET') {
    errors.push(`Unexpected write ${pathname}`);
    return route.abort();
  }
  if (pathname === '/api/v1/auth/me') return route.fulfill({ json: {
    role: 'admin', id: 'offline', username: 'offline', enabled: true, must_change_password: false,
  } });
  if (pathname === '/api/v1/system/preferences') return route.fulfill({ json: {
    platform_name: '本地验收', display_density: 'comfortable', timezone: 'Asia/Shanghai', default_page: 'dashboard',
  } });
  if (pathname === '/api/v1/incidents') return route.fulfill({ json: { items: incidents, total: incidents.length } });
  if (pathname === '/api/v1/incidents/Alpha/timeline') {
    reads.alpha++;
    await delayed.promise;
    return route.fulfill({ json: rows('Alpha', 'Note A') });
  }
  if (pathname === '/api/v1/incidents/Beta/timeline') {
    if (++reads.beta === 3) return route.fulfill({ status: 503, json: { detail: 'private-error' } });
    return route.fulfill({ json: rows('Beta', reads.beta > 3 ? '刷新成功' : 'Note B') });
  }
  if (pathname === '/api/v1/incidents/Beta') return route.fulfill({ json: {
    ...incidents[1], description: ++reads.detail === 1 ? '原始描述' : '最新描述',
  } });
  if (pathname === '/api/v1/incidents/Beta/tickets') {
    reads.tickets++;
    return route.fulfill({ json: [{ id: 't', incident_id: 'Beta', title: '已有工单', priority: 'high', status: 'open' }] });
  }
  if (pathname === '/api/v1/reports') return route.fulfill({ json: reportPage(reports, searchParams) });
  if (pathname === '/api/v1/scan-tasks') return route.fulfill({ json: [] });
  if (pathname !== '/' && !/^\/assets\/[\w.-]+$/.test(pathname)) return route.abort();
  return route.fulfill({ path: fileURLToPath(new URL(pathname === '/' ? 'index.html' : pathname.slice(1), dist)) });
}

async function timelines() {
  await page.goto(`${origin}?page=incidents`);
  const a = page.getByLabel('查看 Alpha 时间线');
  const requested = page.waitForRequest('**/Alpha/timeline');
  await a.click();
  await requested;
  const panel = page.getByRole('dialog');
  await panel.getByText('Alpha · 不可变时间线').waitFor();
  await panel.locator('.ant-skeleton').waitFor();
  // Reproduce rapid clicks even when the drawer mask already covers the table.
  await a.dispatchEvent('click');
  await page.getByLabel('查看 Beta 时间线').dispatchEvent('click');
  await panel.getByText('Note B').waitFor();
  delayed.resolve();
  await panel.locator('.ant-drawer-close').click();
  await panel.waitFor({ state: 'hidden' });
  assert.equal(reads.alpha, 1);
  assert.equal(await page.getByText('Note A').count(), 0);
}

async function refreshDetail() {
  await page.getByLabel('查看 Beta 详情').click();
  const panel = page.getByRole('dialog');
  await panel.getByText('Note B').waitFor();
  await panel.getByText('加载工单').click();
  await panel.getByText('已有工单').waitFor();
  await panel.getByLabel('刷新故障详情').click();
  const history = panel.getByRole('region', { name: '处置时间线' });
  await history.getByText(/上次成功读取/).waitFor();
  await panel.getByText('最新描述').waitFor();
  assert.equal(await history.getByText('Note B').isVisible(), true);
  assert.equal(await panel.getByText('已有工单').isVisible(), true);
  assert.doesNotMatch(await panel.innerText(), /private-error/);
  await history.getByRole('button', { name: /重\s*试/ }).click();
  await history.getByText('刷新成功').waitFor();
  assert.deepEqual(reads, { alpha: 1, beta: 4, detail: 2, tickets: 2 });
}

async function reportFilter() {
  await page.goto(`${origin}?page=reports`);
  await page.locator('.reports-page .ant-pagination-item-3').click();
  await page.getByText('测试扫描 21', { exact: true }).waitFor();
  await page.getByPlaceholder('搜索任务、资产名或 IP').fill('生产');
  await page.getByText('生产扫描 1', { exact: true }).waitFor();
  assert.equal(await page.locator('.reports-page tbody tr[data-row-key]').count(), 10);
}

try {
  page.setDefaultTimeout(10_000);
  page.on('pageerror', error => errors.push(error.message));
  await page.route('**/*', offline);
  await timelines();
  await refreshDetail();
  await reportFilter();
  assert.deepEqual(errors, []);
  console.log('离线浏览器验证通过，报告筛选显示前 10 条。故障读取次数', reads);
} finally {
  delayed.resolve();
  await browser.close();
}
