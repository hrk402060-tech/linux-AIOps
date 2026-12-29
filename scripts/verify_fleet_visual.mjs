import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { assetFixture, snapshotFixture, trendsFixture } from '../frontend/src/pages/server-monitoring/testFixtures.ts';

const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_MODULE || 'playwright');
const dist = new URL('../frontend/dist/', import.meta.url);
const output = new URL('../.artifacts/fleet-131/', import.meta.url);
const errors = [];
const trends = [];
const metrics = { cpu_count: 8, cpu_percent: 20, memory_percent: 45, disk_percent: 30, load_1m: 1.2 };
const assets = [
  assetFixture('a', metrics),
  { ...assetFixture('b', { ...metrics, cpu_percent: 98 }), asset_name: 'API 网关', active_alerts: 3,
    resource_statuses: { cpu: 'critical', memory: 'normal', disk: 'normal', load: 'normal' } },
  { ...assetFixture('c'), asset_name: '数据库主节点', host: '192.0.2.15', failure_kind: 'ssh', active_alerts: 1,
    latest_snapshot: { ...snapshotFixture('c'), status: 'offline' } },
  { ...assetFixture('d'), asset_name: 'production-monitoring-app-worker-02', host: '192.0.2.16', failure_kind: 'authentication',
    latest_snapshot: { ...snapshotFixture('d'), status: 'failed', error_message: 'SSH 登录认证失败：请检查用户名、密码或私钥' } },
  { ...assetFixture('e', metrics), asset_name: '日志服务', host: '192.0.2.17', stale: true, pending_vulnerabilities: 2 },
];
Object.assign(assets[3].policy, {
  maintenance_start: new Date(Date.now() - 3600_000).toISOString(),
  maintenance_end: new Date(Date.now() + 3600_000).toISOString(),
});

/** @param {import('playwright').Route} route */
async function offline(route) {
  const { pathname, searchParams } = new URL(route.request().url());
  if (route.request().method() !== 'GET') {
    errors.push(`unexpected write ${pathname}`);
    return route.abort();
  }
  if (pathname === '/api/v1/auth/me') return route.fulfill({ json: {
    id: 'offline', username: 'offline', enabled: true, must_change_password: false, role: 'admin',
  } });
  if (pathname === '/api/v1/system/preferences') return route.fulfill({ json: {
    platform_name: '本地验收', display_density: 'comfortable', timezone: 'Asia/Shanghai', default_page: 'server-monitoring',
  } });
  if (pathname === '/api/v1/assets') return route.fulfill({ json: [] });
  if (pathname === '/api/v1/events' || pathname.startsWith('/api/v1/diagnostic-grants')) {
    return route.fulfill({ json: { items: [], total: 0 } });
  }
  if (pathname === '/api/v1/monitoring/overview') return route.fulfill({ json: {
    assets: assets.slice(0, 2).map(({ asset_id, asset_name }, index) => ({
      asset_id, asset_name, policy: {
        asset_id, cpu_threshold: 85, memory_threshold: 85, swap_threshold: 80, disk_threshold: 85,
        inode_threshold: 85, load_threshold: 8, duration_minutes: 5, recovery_notify: true,
        maintenance_start: index ? null : '2026-12-12T17:00:00Z',
        maintenance_end: index ? null : '2026-12-12T19:00:00Z',
      },
    })),
  } });
  if (pathname === '/api/v1/monitoring/fleet') return route.fulfill({ json: {
    assets, generated_at: new Date().toISOString(), stale_after_seconds: 900,
  } });
  if (pathname === '/api/v1/monitoring/fleet/trends') {
    trends.push(searchParams.getAll('asset_ids'));
    return route.fulfill({ json: trendsFixture });
  }
  const id = pathname.match(/^\/api\/v1\/monitoring\/assets\/(\w+)\/snapshots$/)?.[1];
  if (id) return route.fulfill({ json: assets.filter(asset => asset.asset_id === id).map(asset => asset.latest_snapshot) });
  if (pathname !== '/' && !/^\/assets\/[\w.-]+$/.test(pathname)) return route.abort();
  return route.fulfill({ path: fileURLToPath(new URL(pathname === '/' ? 'index.html' : pathname.slice(1), dist)) });
}

/** @param {import('playwright').Page} page @param {string} name */
async function capture(page, name) {
  await page.mouse.move(0, 0);
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.screenshot({ path: fileURLToPath(new URL(`${name}.png`, output)), animations: 'disabled' });
  const sizes = await page.evaluate(() => ({
    overflow: document.documentElement.scrollWidth - innerWidth,
    clipped: [...document.querySelectorAll('.fleet-card-button, .fleet-kpi, .fleet-card-resources, .fleet-details')]
      .filter(node => node.scrollWidth > node.clientWidth + 1).map(node => node.className),
    top: Math.round(document.querySelector('.fleet-card').getBoundingClientRect().top),
    metric: Math.round(document.querySelector('.fleet-metric strong').getBoundingClientRect().bottom),
  }));
  console.log(name, sizes);
  assert.ok(sizes.overflow <= 0);
  assert.deepEqual(sizes.clipped, []);
  assert.ok(sizes.metric <= page.viewportSize().height);
}

/** @param {import('playwright').Page} page @param {number} width */
async function verify(page, width) {
  const button = name => page.getByRole('button', { name });
  await page.goto('http://workspace.test/?page=server-monitoring');
  await page.getByTestId('server-a').waitFor();
  assert.equal(await page.locator('.fleet-kpi').count(), 5);
  assert.equal(await page.locator('.fleet-distribution').count(), 0);
  assert.equal(await page.locator('.fleet-filter-toggle').isVisible(), width <= 720);
  assert.match(await page.locator('.fleet-card').first().innerText(), /SSH 连接失败/);
  assert.match(await page.getByTestId('server-d').innerText(), /SSH 认证失败\s*维护中/);
  assert.match(await button(/需要关注/).innerText(), /3/);
  await capture(page, `${width}-cards`);
  if (width > 850) {
    const first = await page.getByTestId('server-c').boundingBox();
    const second = await page.getByTestId('server-b').boundingBox();
    assert.equal(first.height, second.height);
  }
  if (width <= 720) {
    const toggle = page.locator('.fleet-filter-toggle');
    assert.equal(await page.locator('.fleet-options').isVisible(), false);
    await toggle.tap();
    await page.locator('.fleet-options').waitFor();
    await capture(page, `${width}-filters`);
    await toggle.tap();
  }
  await button(/在线服务器/).click();
  assert.equal(await page.locator('.fleet-card').count(), 2);
  assert.equal(await page.locator('.fleet-metric strong').first().innerText(), '98.0%');
  await capture(page, `${width}-online`);
  const read = page.waitForRequest(req => new URL(req.url()).searchParams.getAll('asset_ids').join() === 'b,c');
  await button(/活动告警/).click();
  await read;
  assert.equal(await page.locator('.fleet-card').count(), 2);
  assert.match(await button(/活动告警/).innerText(), /4/);
  await button(/活动告警/).click();
  assert.equal(await page.locator('.fleet-card').count(), 5);
  await button('查看 数据库主节点 监控详情').click();
  await page.locator('#monitor-detail-c').waitFor();
  await button('紧凑列表').click();
  await capture(page, `${width}-detail`);
  const detail = await page.locator('#monitor-detail-c').boundingBox();
  const next = await page.getByTestId('server-d').boundingBox();
  assert.ok(detail.y + detail.height <= next.y);
  await button('查看 API 网关 监控详情').click();
  await page.locator('#monitor-detail-b').waitFor();
  assert.equal(await page.locator('#monitor-detail-c').count(), 0);
  await button('收起 API 网关 详情').click();
  await capture(page, `${width}-compact`);
  await button('趋势统计口径').click();
  await page.getByText(/末次采样失败或缺值/).waitFor();
  await page.mouse.click(1, 1);
  await button(/需要关注/).click();
  assert.equal(await page.locator('.fleet-card').count(), 3);
  assert.equal(await page.getByTestId('server-d').count(), 0);
  if (width <= 720) await page.locator('.fleet-filter-toggle').tap();
  const select = page.locator('.fleet-options .ant-select').filter({
    has: page.getByRole('combobox', { name: '服务器状态' }),
  });
  await select.locator('.ant-select-selector').click();
  const menu = page.locator('.ant-select-dropdown:visible');
  await menu.waitFor();
  await menu.hover();
  await page.mouse.wheel(0, 480);
  await menu.getByText('维护中', { exact: true }).click();
  if (width <= 720) await page.locator('.fleet-filter-toggle').tap();
  assert.equal(await page.locator('.fleet-card').count(), 1);
  await page.getByTestId('server-d').getByRole('button').click();
  const maintenance = page.locator('#monitor-detail-d');
  await maintenance.waitFor();
  assert.match(await maintenance.innerText(), /维护中/);
  assert.match(await maintenance.innerText(), /上次采集：SSH 登录认证失败/);
  await capture(page, `${width}-maintenance`);
}

/** @param {import('playwright').Page} page @param {number} width */
async function verifyPolicy(page, width) {
  await page.goto('http://workspace.test/?page=alerts');
  await page.getByRole('button', { name: '告警策略' }).click();
  const dialog = page.getByRole('dialog', { name: '服务器告警策略' });
  const inputs = dialog.locator('.ant-picker input');
  for (const index of [0, 1, 0]) {
    await dialog.locator('.ant-select-selector').click();
    await page.locator('.ant-select-dropdown:visible').getByText(assets[index].asset_name, { exact: true }).click();
    await dialog.getByText(/维护窗口.*Asia\/Shanghai/).waitFor();
    const values = await inputs.evaluateAll(nodes => nodes.map(node => node.value));
    assert.deepEqual(values, index ? ['', ''] : ['2026-12-13 01:00:00', '2026-12-13 03:00:00']);
  }
  await page.mouse.move(0, 0);
  await page.screenshot({ path: fileURLToPath(new URL(`${width}-policy.png`, output)), animations: 'disabled' });
  assert.ok(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth));
  assert.deepEqual(await inputs.evaluateAll(nodes => nodes.map(node => Math.max(0, node.scrollWidth - node.clientWidth))),
    [0, 0], `clipped maintenance times at ${width}px`);
  console.log(`${width}-policy: switched hosts and verified platform timezone`);
}

const browser = await chromium.launch({ headless: true, executablePath: process.env.CHROMIUM_PATH });
try {
  for (const [width, height] of [[390, 844], [320, 700], [1024, 768], [1440, 900], [2543, 1246]]) {
    const page = await browser.newPage({ viewport: { width, height }, hasTouch: width <= 720,
      timezoneId: 'America/New_York', reducedMotion: 'reduce' });
    page.setDefaultTimeout(8000);
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', offline);
    await verify(page, width);
    if (width <= 390 || width === 1440) await verifyPolicy(page, width);
    await page.close();
  }
  assert.ok(trends.some(ids => ids.join() === 'a,b,c,d,e'));
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
