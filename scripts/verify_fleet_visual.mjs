import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { assetFixture, snapshotFixture, trendsFixture } from '../frontend/src/pages/server-monitoring/testFixtures.ts';

const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_MODULE || 'playwright');
const dist = new URL('../frontend/dist/', import.meta.url);
const output = new URL('../.artifacts/fleet-130/', import.meta.url);
const errors = [];
const trends = [];
const metrics = { cpu_count: 8, cpu_percent: 20, memory_percent: 45, disk_percent: 30, load_1m: 1.2 };
const assets = [
  assetFixture('a', metrics),
  { ...assetFixture('b', { ...metrics, cpu_percent: 98 }), asset_name: 'API 网关', active_alerts: 3,
    resource_statuses: { cpu: 'critical', memory: 'normal', disk: 'normal', load: 'normal' } },
  { ...assetFixture('c'), asset_name: '数据库主节点', host: '192.0.2.15', failure_kind: 'ssh', active_alerts: 1,
    latest_snapshot: { ...snapshotFixture('c'), status: 'offline' } },
  { ...assetFixture('d'), asset_name: 'production-monitoring-app-worker-02', host: '192.0.2.16', failure_kind: 'collection',
    latest_snapshot: { ...snapshotFixture('d'), status: 'offline' } },
  { ...assetFixture('e', metrics), asset_name: '日志服务', host: '192.0.2.17', stale: true, pending_vulnerabilities: 2 },
];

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
  await capture(page, `${width}-cards`);
  if (width > 850) {
    const first = await page.getByTestId('server-c').boundingBox();
    const second = await page.getByTestId('server-d').boundingBox();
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
}

const browser = await chromium.launch({ headless: true, executablePath: process.env.CHROMIUM_PATH });
try {
  for (const [width, height] of [[390, 844], [320, 700], [1024, 768], [1440, 900], [2543, 1246]]) {
    const page = await browser.newPage({ viewport: { width, height }, hasTouch: width <= 720, reducedMotion: 'reduce' });
    page.setDefaultTimeout(8000);
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', offline);
    await verify(page, width);
    await page.close();
  }
  assert.ok(trends.some(ids => ids.join() === 'a,b,c,d,e'));
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
