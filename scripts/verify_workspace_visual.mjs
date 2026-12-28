import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const dist = new URL('../frontend/dist/', import.meta.url);
const browser = await chromium.launch({ headless: true, executablePath: process.env.CHROMIUM_PATH });

/** Compare the rendered theme across the shell, portals and settings. */
async function selection(locator) {
  await locator.waitFor();
  return locator.evaluate((element) => {
    const { color, backgroundColor, backgroundImage } = getComputedStyle(element);
    return { color, backgroundColor, backgroundImage };
  });
}

/** Check alignment after the desktop sidebar has been collapsed and resized. */
async function checkViewport(page, width, offset) {
  await page.setViewportSize({ width, height: 844 });
  await page.mouse.move(width - 1, 1);
  await page.waitForTimeout(80);
  const layout = await page.locator('.workspace').evaluate((workspace) => {
    const title = getComputedStyle(workspace.querySelector('h1'));
    return {
      left: workspace.getBoundingClientRect().left,
      overflow: document.documentElement.scrollWidth - innerWidth,
      size: title.fontSize,
      line: title.lineHeight,
    };
  });
  assert.deepEqual(layout, { left: offset, overflow: 0, size: width <= 600 ? '26px' : '30px', line: width <= 600 ? '34px' : '38px' });
}

try {
  const page = await browser.newPage({ reducedMotion: 'reduce', viewport: { width: 1440, height: 900 } });
  const errors = [];
  page.on('pageerror', (error) => errors.push(error.message));
  // Serve only the built application. The shell must also work without business data.
  await page.route('**/*', (route) => {
    const { pathname } = new URL(route.request().url());
    if (pathname === '/api/v1/auth/me') return route.fulfill({
      json: { id: 'visual', username: 'visual', display_name: '界面检查', role: 'admin', enabled: true, must_change_password: false, created_at: '2026-09-16T00:00:00Z', last_login_at: null },
    });
    if (pathname.startsWith('/api/')) return route.fulfill({ status: 503, json: { detail: 'Offline fixture' } });
    if (pathname !== '/' && !/^\/assets\/[\w.-]+$/.test(pathname)) return route.abort();
    return route.fulfill({ path: fileURLToPath(new URL(pathname === '/' ? 'index.html' : pathname.slice(1), dist)) });
  });
  await page.goto('http://workspace.test/');
  const button = (name) => page.getByRole('button', { name, exact: true });
  const tabs = page.getByRole('navigation', { name: '工作台切换' });

  const current = await selection(page.locator('.desktop-sider .ant-menu-item-selected'));
  assert.deepEqual(current, { color: 'rgb(37, 99, 235)', backgroundColor: 'rgb(238, 244, 255)', backgroundImage: 'none' });
  await checkViewport(page, 1440, 232);

  const header = await selection(page.locator('.topbar'));
  assert.equal(header.backgroundColor, 'rgb(11, 21, 38)');
  assert.equal(header.color, 'rgb(203, 213, 225)');
  assert.equal(await page.locator('.topbar .brand').getAttribute('aria-label'), 'Linux 智能综合运维平台');
  assert.equal(await page.locator('.topbar .brand .sentinel-mark').count(), 1);
  assert.equal(await tabs.getByRole('button').count(), 3);
  assert.equal(await tabs.getByRole('button', { name: '工作台' }).getAttribute('aria-current'), 'page');
  assert.ok((await page.locator('.topbar .topbar-search').boundingBox()).width >= 280);

  // Workspace switching is now a first-class top navigation control.
  await tabs.getByRole('button', { name: '监控告警' }).click();
  await page.waitForFunction(() => document.querySelector('.desktop-sider .workspace-nav-heading strong')?.textContent === '监控告警');
  assert.equal(await tabs.getByRole('button', { name: '监控告警' }).getAttribute('aria-current'), 'page');
  await tabs.getByRole('button', { name: '工作台' }).click();
  await page.waitForFunction(() => document.querySelector('.desktop-sider .workspace-nav-heading strong')?.textContent === '工作台');

  await button('收起侧栏').click();
  await button('展开侧栏').waitFor();
  await checkViewport(page, 1024, 72);
  assert.equal(await tabs.getByRole('button').count(), 3);
  await checkViewport(page, 390, 0);

  await button('打开导航').click();
  await page.locator('.mobile-navigation .ant-menu-item-selected').waitFor();
  assert.deepEqual(await selection(page.locator('.mobile-navigation .ant-menu-item-selected')), current);
  const mobileTabs = page.locator('.mobile-navigation .workspace-tabs-mobile');
  assert.equal(await mobileTabs.getByRole('button').count(), 3);
  await mobileTabs.getByRole('button', { name: '安全中心' }).click();
  await page.waitForFunction(() => document.querySelector('.topbar-context strong')?.textContent === '漏洞扫描');
  await button('打开导航').click();
  await page.locator('.mobile-navigation .workspace-tabs-mobile').getByRole('button', { name: '工作台' }).click();
  await page.waitForFunction(() => document.querySelector('.topbar-context strong')?.textContent === '综合总览');
  await page.locator('.mobile-navigation').waitFor({ state: 'hidden' });

  await button('打开系统设置').click();
  assert.deepEqual(await selection(page.locator('.platform-settings-categories .is-active')), {
    color: 'rgb(37, 99, 235)', backgroundColor: 'rgb(237, 244, 255)', backgroundImage: 'none',
  });
  await button('返回工作台').click();
  await page.locator('.preview-heading').waitFor();
  await checkViewport(page, 1440, 72);
  assert.deepEqual(errors, []);
  console.log('Workspace palette, headings and desktop/mobile navigation passed.');
} finally {
  await browser.close();
}
