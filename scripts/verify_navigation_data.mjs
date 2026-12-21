import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { dashboardFixture } from '../frontend/src/test/dashboardFixture.ts';

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const dist = new URL('../frontend/dist/', import.meta.url);
const browser = await chromium.launch({ headless: true, executablePath: process.env.CHROMIUM_PATH });
const rows = Array.from({ length: 10 }, (_, i) => ({
  id: `host-${i}`, name: `测试入口 ${i}`, host: `192.0.2.${i + 1}`, labels: [],
  status: 'online', environment: 'production', os_family: 'ubuntu', lifecycle_status: 'enabled',
  group_name: '本地测试', ssh_port: 22,
}));
const errors = [];
const pending = [];
const settings = [];
const scripts = [];
const nextAsset = Array.from({ length: 5 }, () => Promise.withResolvers());
const settingsReady = Promise.withResolvers();
const codeReady = Promise.withResolvers();
let settingsCode;
let restricted = false;
const overviewReads = [];
let assetWrites = 0;
const dashboardKeys = {
  operations: ['operations', 'attention_items', 'active_alerts'],
  services: ['assets', 'catalog', 'service_health', 'resource_trends', 'vulnerabilities'],
  history: ['knowledge', 'recent_scans'],
};

/** @param {import('playwright').Route} route */
async function offline(route) {
  const { pathname, searchParams } = new URL(route.request().url());
  if (pathname === '/api/v1/assets/host-0' && route.request().method() === 'PATCH') {
    assetWrites++;
    assert.equal(route.request().postDataJSON().name, '保存失败草稿');
    return route.fulfill({ status: 503, json: { detail: '模拟保存失败' } });
  }
  if (route.request().method() !== 'GET') {
    errors.push(`unexpected write ${pathname}`);
    return route.abort();
  }
  if (pathname === '/api/v1/auth/me') return route.fulfill({ json: {
    id: 'offline', username: 'offline', enabled: true, must_change_password: false,
    ...(restricted ? { role: 'operator', access_revision: 2, permissions: ['dashboard:read'] } : { role: 'admin' }),
  } });
  if (pathname === '/api/v1/system/preferences') return route.fulfill({ json: {
    platform_name: '本地验收', display_density: 'comfortable', timezone: 'Asia/Shanghai', default_page: 'dashboard',
  } });
  if (pathname === '/api/v1/dashboard') {
    const section = searchParams.get('section');
    overviewReads.push(section);
    return route.fulfill({ json: Object.fromEntries(dashboardKeys[section].map(key => [key, dashboardFixture[key]])) });
  }
  if (pathname === '/api/v1/assets') {
    pending.push(route);
    nextAsset[pending.length - 1]?.resolve(route);
    return;
  }
  if (pathname === '/api/v1/system/settings') {
    settings.push(route);
    settingsReady.resolve(route);
    return;
  }
  if (pathname !== '/' && !/^\/assets\/[\w.-]+$/.test(pathname)) return route.abort();
  if (pathname.endsWith('.js')) scripts.push(pathname);
  if (pathname.startsWith('/assets/PlatformSettingsPage-') && pathname.endsWith('.js')) {
    settingsCode = route;
    codeReady.resolve(route);
    return;
  }
  return route.fulfill({ path: fileURLToPath(new URL(pathname === '/' ? 'index.html' : pathname.slice(1), dist)) });
}

try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 740 }, reducedMotion: 'reduce' });
  page.setDefaultTimeout(8000);
  await page.clock.install();
  page.on('pageerror', error => errors.push(error.message));
  await page.route('**/*', offline);
  await page.goto('http://workspace.test/');
  const menu = page.locator('.desktop-sider .nav-menu');
  const assets = menu.getByText('服务器资产', { exact: true });
  const overview = menu.getByText('综合总览', { exact: true });
  const search = page.getByPlaceholder('搜索名称、地址、分组或标签');
  await page.getByRole('button', { name: /服务器状态/ }).waitFor();
  const initialScripts = scripts.slice();
  assert.ok(!initialScripts.some(name => /TerminalPage|PlatformSettingsPage|KubernetesManagementPage|OperationsAssistantPage|UserDocsPage|SystemPage/.test(name)));
  const initial = page.waitForRequest('**/api/v1/assets');
  await assets.hover();
  await initial;
  await nextAsset[0].promise;
  await assets.click();
  await search.waitFor();
  assert.equal(await search.isEnabled(), true);
  assert.equal(await page.locator('.assets-page .ant-skeleton').first().isVisible(), true);
  assert.doesNotMatch(await page.locator('.metric-band').innerText(), /0/);
  await overview.click();
  await assets.click();
  assert.equal(pending.length, 1);
  await pending[0].fulfill({ json: rows });
  await page.getByText(rows[0].name, { exact: true }).waitFor();
  await search.fill('入口');
  const refresh = page.waitForRequest('**/api/v1/assets');
  await page.getByRole('button', { name: '刷新', exact: true }).click();
  await refresh;
  await nextAsset[1].promise;
  const offset = await page.evaluate(() => { window.scrollTo(0, 160); return window.scrollY; });
  assert.ok(offset > 0);
  await overview.click();
  await assets.click();
  const frame = await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => resolve({
    offset: window.scrollY,
    first: document.querySelector('.assets-page .ant-table-row')?.innerText,
    blocked: !!document.querySelector('.assets-page .ant-skeleton, .ant-spin-blur, .auth-loading'),
  }))));
  assert.match(frame.first, /测试入口 0/);
  assert.equal(frame.offset, offset);
  assert.equal(frame.blocked, false);
  assert.equal(await search.inputValue(), '入口');
  assert.equal(pending.length, 2);
  await pending[1].fulfill({ status: 503, json: { detail: '服务暂不可用' } });
  await page.getByText(/保留上次数据/).waitFor();
  await page.getByText(/上次成功读取/).waitFor();
  assert.equal(await page.getByText(rows[0].name, { exact: true }).isVisible(), true);
  const retry = page.waitForRequest('**/api/v1/assets');
  await page.getByRole('button', { name: /重\s*试/ }).click();
  await retry;
  await nextAsset[2].promise;
  await pending[2].fulfill({ json: [{ ...rows[0], name: '更新入口' }] });
  await page.getByText('更新入口', { exact: true }).waitFor();
  assert.equal(await search.inputValue(), '入口');
  assert.equal(pending.length, 3);
  assert.deepEqual(overviewReads.slice().sort(), Object.keys(dashboardKeys).sort());
  await page.getByRole('button', { name: '编辑 更新入口' }).click();
  const drawer = page.getByRole('dialog');
  const field = drawer.getByLabel('资产名称');
  await field.fill('保存失败草稿');
  await drawer.getByRole('button', { name: /保\s*存/ }).click();
  await page.getByText('模拟保存失败').waitFor();
  assert.equal(await field.inputValue(), '保存失败草稿');
  assert.equal(assetWrites, 1);
  await drawer.getByRole('button', { name: /取\s*消/ }).click();
  await drawer.waitFor({ state: 'hidden' });

  const gear = page.getByRole('button', { name: '打开系统设置' });
  const back = page.getByRole('button', { name: '返回工作台' });
  const codeRequest = page.waitForRequest('**/assets/PlatformSettingsPage-*.js');
  await gear.click();
  await codeRequest;
  await codeReady.promise;
  await page.locator('section[aria-busy=true] .ant-skeleton').first().waitFor();
  await back.click();
  assert.equal(await search.inputValue(), '入口');
  assert.equal(settings.length, 0);
  const settingsRequest = page.waitForRequest('**/api/v1/system/settings');
  await gear.click();
  const codePath = new URL(settingsCode.request().url()).pathname.slice(1);
  await settingsCode.fulfill({ path: fileURLToPath(new URL(codePath, dist)) });
  await settingsRequest;
  await settingsReady.promise;
  await page.locator('.settings-tab-body .ant-skeleton').waitFor();
  assert.equal(await back.isEnabled(), true);
  await settings[0].fulfill({ status: 503, json: { detail: '暂时不可用' } });
  await page.getByText('系统设置读取失败').waitFor();
  assert.equal(await page.getByRole('button', { name: /重\s*试/ }).isEnabled(), true);
  await back.click();
  await page.getByText('更新入口', { exact: true }).waitFor();
  assert.equal(await search.inputValue(), '入口');
  assert.equal(pending.length, 3);

  await page.context().setOffline(true);
  await page.waitForFunction(() => !navigator.onLine);
  await page.getByRole('button', { name: '刷新', exact: true }).click();
  await page.getByText(/当前网络离线/).waitFor();
  assert.equal(await page.getByText('更新入口', { exact: true }).isVisible(), true);
  const recovery = page.waitForRequest('**/api/v1/assets');
  await page.context().setOffline(false);
  await recovery;
  await (await nextAsset[3].promise).fulfill({ json: [] });
  await page.getByText('暂无资产', { exact: true }).waitFor();
  assert.match(await page.locator('.metric-band').innerText(), /0/);
  const reload = page.waitForRequest('**/api/v1/assets');
  await page.getByRole('button', { name: '刷新', exact: true }).click();
  await reload;
  await (await nextAsset[4].promise).fulfill({ json: rows });
  await page.getByText(rows[0].name, { exact: true }).waitFor();
  restricted = true;
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await page.getByText('需要关注', { exact: true }).waitFor();
  assert.equal(await assets.count(), 0);
  assert.equal(await page.getByText(rows[0].name, { exact: true }).count(), 0);
  assert.equal(await gear.count(), 0);
  assert.equal(pending.length, 5);
  assert.deepEqual(overviewReads.slice(3).sort(), Object.keys(dashboardKeys).sort());

  // Keep the login valid across the dashboard deadline without extending the data lifetime.
  await page.clock.fastForward(8_000);
  const identity = page.waitForResponse('**/api/v1/auth/me');
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await (await identity).finished();
  await page.context().setOffline(true);
  await page.waitForFunction(() => !navigator.onLine);
  await page.clock.fastForward(53_000);
  await page.getByText(/当前网络离线/).waitFor();
  assert.equal(await page.locator('.dashboard-preview-page .ant-skeleton, .preview-kpi').count(), 0);
  assert.equal(overviewReads.length, 6);
  await page.context().setOffline(false);
  await page.getByText('需要关注', { exact: true }).waitFor();
  assert.deepEqual(overviewReads.slice(6).sort(), Object.keys(dashboardKeys).sort());
  assert.deepEqual(errors, []);
  console.log({ initialScripts, overviewReads, assetReads: pending.length, restoredScroll: offset,
    retainedOnFailure: true, assetWrites, settingsBack: true, offlineExpiry: true, offlineRecovery: true, revocation: true });
} finally {
  await browser.close();
}
