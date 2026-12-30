import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_MODULE || 'playwright');
const dist = new URL('../frontend/dist/', import.meta.url);
const origin = 'http://workspace.test';
const timestamp = '2026-12-30T02:00:00Z';
const diagnosticError = 'SchedulerError_' + 'x'.repeat(140);
const status = {
  checked_at: timestamp, database_status: 'ok', database_engine: 'PostgreSQL', schema_revision: '20261120_57',
  monitoring_interval_seconds: 300, knowledge_sync_interval_seconds: 28800,
  terminal: { max_connections: 8, idle_timeout_seconds: 900, max_duration_seconds: 3600 },
  security: { scan_read_only_default: true, ai_direct_execution: false, credential_encryption: 'AES', authentication: 'Local' },
  diagnostic_scheduler: { status: 'error', last_loop_at: timestamp, last_error: diagnosticError },
  schedulers: {
    monitoring: { status: 'waiting', last_success_at: null, last_error_at: null },
    knowledge: { status: 'error', last_success_at: timestamp, last_error_at: timestamp },
  },
};
const asset = { id: 'asset', name: 'Server', host: '192.0.2.1', labels: [] };
const relation = {
  id: 'link', service_id: 'orders', asset_id: asset.id, asset_name: asset.name, asset_host: asset.host,
  relation_role: 'primary',
};

/**
 * @typedef {import('playwright').Page} Page
 * @typedef {{ status: string, writes: string[], errors: string[], gate?: Promise<void> }} State
 */

/** @param {string} id @param {string} name */
function entity(id, name) {
  return { id, code: id.toUpperCase(), name, description: '', lifecycle_status: 'active' };
}

/** @param {State} state */
function tree(state) {
  const assets = state.status ? [{ ...relation, status: state.status }] : [];
  return { businesses: [{ ...entity('store', 'Store'), applications: [{
    ...entity('app', 'Shop'), business_id: 'store', services: [
      { ...entity('orders', 'Orders'), service_type: 'api', application_id: 'app', assets, apis: [] },
      { ...entity('stock', 'Inventory'), service_type: 'api', application_id: 'app', assets: [], apis: [] },
    ],
  }] }] };
}

/** @param {Page} page @param {State} state */
async function mockRequests(page, state) {
  await page.route('**/*', async route => {
    const req = route.request();
    const { origin: source, pathname: path } = new URL(req.url());
    if (source === origin && req.method() === 'GET') {
      if (path === '/' || /^\/assets\/[\w.-]+$/.test(path)) {
        return route.fulfill({ path: fileURLToPath(new URL(path === '/' ? 'index.html' : path.slice(1), dist)) });
      }
      if (path.endsWith('/auth/me')) return route.fulfill({ json: {
        id: 'admin', username: 'admin', role: 'admin', enabled: true, must_change_password: false,
      } });
      if (path.endsWith('/system/preferences')) return route.fulfill({ json: {
        platform_name: 'Offline', timezone: 'Asia/Shanghai', display_density: 'comfortable', default_page: 'dashboard',
      } });
      if (path.endsWith('/system/status')) return route.fulfill({ json: status });
      if (path.endsWith('/assets')) return route.fulfill({ json: [asset] });
      if (path.endsWith('/cmdb/tree')) return route.fulfill({ json: tree(state) });
      return route.fulfill({ json: [] });
    }
    if (source === origin && req.method() === 'POST' && path === '/api/v1/cmdb/services/orders/assets') {
      assert.deepEqual(req.postDataJSON(), { asset_id: asset.id, relation_role: relation.relation_role });
      state.writes.push('bind');
      state.status = 'active';
      return route.fulfill({ json: { ...relation, status: state.status }, status: 201 });
    }
    if (source === origin && req.method() === 'PATCH' && path === '/api/v1/cmdb/service-assets/link') {
      const next = req.postDataJSON().status;
      state.writes.push(next);
      if (state.gate) await state.gate;
      state.status = next;
      return route.fulfill({ json: { ...relation, status: next } });
    }
    state.errors.push(`Unexpected ${req.method()} ${path}`);
    return route.abort();
  });
}

/** @param {Page} page @param {State} state */
async function checkCatalog(page, state) {
  await page.goto(`${origin}/?page=cmdb`);
  const orders = page.getByLabel('选择服务 Orders', { exact: true });
  const panel = page.getByRole('complementary', { name: '服务详情' });
  const count = n => orders.getByText(`${n} 台服务器`, { exact: false }).waitFor();
  const expectRelation = async (active, operation) => {
    await count(active ? 1 : 0);
    assert.equal(await panel.getByRole('heading', { name: 'Orders' }).isVisible(), true, `${operation}: selection lost`);
    await panel.getByLabel(active ? '解绑 Server' : '恢复关系 Server').waitFor();
  };
  await orders.click();
  await panel.getByRole('button', { name: '绑定服务器' }).click();
  const dialog = page.getByRole('dialog', { name: '绑定承载服务器' });
  await dialog.getByRole('combobox', { name: '服务器' }).click();
  await page.locator('.ant-select-item-option').filter({ hasText: asset.host }).click();
  await dialog.getByRole('button', { name: '确认绑定' }).click();
  await dialog.waitFor({ state: 'hidden' });
  await expectRelation(true, 'bind');
  await panel.getByLabel('解绑 Server').click();
  await expectRelation(false, 'unlink');
  await panel.getByLabel('恢复关系 Server').click();
  await expectRelation(true, 'restore');
  for (const switchService of [true, false]) {
    let release;
    state.gate = new Promise(resolve => { release = resolve; });
    const pending = page.waitForRequest(r => r.method() === 'PATCH');
    try {
      await Promise.all([pending, panel.getByLabel(switchService ? '解绑 Server' : '恢复关系 Server').click()]);
      if (switchService) await page.getByLabel('选择服务 Inventory', { exact: true }).click();
      else await panel.getByLabel('收起详情').click();
    } finally {
      release();
      state.gate = undefined;
    }
    await count(switchService ? 0 : 1);
    if (switchService) {
      assert.equal(await panel.getByRole('heading', { name: 'Inventory' }).isVisible(), true);
      await orders.click();
    } else assert.equal(await panel.isVisible(), false);
  }
  assert.deepEqual(state.writes, ['bind', 'unlinked', 'active', 'unlinked', 'active']);
}

/** @param {Page} page */
async function checkStatus(page) {
  await page.goto(`${origin}/?page=system`);
  const grid = page.locator('.system-grid');
  await grid.getByText('等待首次运行', { exact: true }).waitFor();
  await grid.getByText(diagnosticError, { exact: true }).waitFor();
  assert.match(await grid.innerText(), /最近成功.*10:00:00/);
  assert.match(await grid.innerText(), /最近异常.*10:00:00/);
  const failures = [];
  for (const width of [320, 360, 375, 390, 414, 768, 1024, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    const result = await grid.evaluate(async root => {
      await document.fonts.ready;
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      const main = root.closest('main');
      const clipped = [];
      for (const panel of root.querySelectorAll('.ops-panel')) {
        const bounds = panel.getBoundingClientRect();
        const nodes = document.createTreeWalker(panel, NodeFilter.SHOW_TEXT);
        while (nodes.nextNode()) {
          const range = document.createRange();
          range.selectNodeContents(nodes.currentNode);
          const rects = [...range.getClientRects()];
          if (!rects.length || rects.some(rect => rect.left < bounds.left - 1 || rect.right > bounds.right + 1)) {
            clipped.push(nodes.currentNode.textContent.slice(0, 24));
          }
        }
      }
      return {
        width: innerWidth, columns: getComputedStyle(root).gridTemplateColumns.split(' ').length,
        overflow: Math.max(main.scrollWidth - main.clientWidth, document.documentElement.scrollWidth - innerWidth),
        clipped,
      };
    });
    if (result.overflow || result.clipped.length || (width <= 414 && result.columns !== 1)
        || (width === 1440 && result.columns !== 2)) failures.push(result);
  }
  assert.deepEqual(failures, []);
}

const browser = await chromium.launch({ headless: true, executablePath: process.env.CHROMIUM_PATH });
try {
  for (const check of [checkStatus, checkCatalog]) {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, serviceWorkers: 'block' });
    const state = { status: '', writes: [], errors: [] };
    page.setDefaultTimeout(10_000);
    page.on('pageerror', error => state.errors.push(error.message));
    await mockRequests(page, state);
    try {
      await check(page, state);
      assert.deepEqual(state.errors, []);
      console.log(check.name, 'passed');
    } catch (error) {
      console.error(check.name, error.message, state.errors);
      process.exitCode = 1;
    } finally {
      await page.close();
    }
  }
} finally {
  await browser.close();
}
