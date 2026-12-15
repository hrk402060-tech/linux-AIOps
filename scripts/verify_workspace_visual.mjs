import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const dist = new URL('../frontend/dist/', import.meta.url);
const browser = await chromium.launch({ headless: true, executablePath: process.env.CHROMIUM_PATH });

/** Compare the rendered theme across the sidebar, portals and settings. */
async function selection(locator) {
  await locator.waitFor();
  return locator.evaluate((element) => {
    const { color, backgroundColor } = getComputedStyle(element);
    return { color, backgroundColor };
  });
}

/** Check alignment after the desktop sidebar has been collapsed and resized. */
async function checkViewport(page, width, offset) {
  await page.setViewportSize({ width, height: 844 });
  await page.mouse.move(width - 1, 1);
  const layout = await page.locator('.workspace').evaluate((workspace) => {
    const title = getComputedStyle(workspace.querySelector('h1'));
    return {
      left: workspace.getBoundingClientRect().left,
      overflow: document.documentElement.scrollWidth - innerWidth,
      size: title.fontSize,
      line: title.lineHeight,
    };
  });
  assert.deepEqual(layout, { left: offset, overflow: 0, size: width === 390 ? '22px' : '24px', line: '32px' });
}

try {
  const page = await browser.newPage({ reducedMotion: 'reduce' });
  const errors = [];
  page.on('pageerror', (error) => errors.push(error.message));
  // Serve only the built application. The shell must also work without business data.
  await page.route('**/*', (route) => {
    const { pathname } = new URL(route.request().url());
    if (pathname === '/api/v1/auth/me') return route.fulfill({
      json: { id: 'visual', username: 'visual', display_name: '界面检查', role: 'admin', enabled: true, must_change_password: false },
    });
    if (pathname.startsWith('/api/')) return route.fulfill({ status: 503, json: { detail: 'Offline fixture' } });
    if (pathname !== '/' && !/^\/assets\/[\w.-]+$/.test(pathname)) return route.abort();
    return route.fulfill({ path: fileURLToPath(new URL(pathname === '/' ? 'index.html' : pathname.slice(1), dist)) });
  });
  await page.goto('http://workspace.test/');
  const button = (name) => page.getByRole('button', { name, exact: true });
  const current = await selection(page.locator('.desktop-sider .ant-menu-item-selected'));
  assert.equal(current.color, 'rgb(22, 122, 91)');
  assert.equal(current.backgroundColor, 'rgb(232, 244, 239)');
  await checkViewport(page, 1440, 232);
  const header = await selection(page.locator('.topbar'));
  assert.equal(header.backgroundColor, (await selection(page.locator('.nav-content'))).backgroundColor);
  assert.equal((await page.locator('.brand').boundingBox()).height, (await page.locator('.topbar').boundingBox()).height);
  await button('切换工作台').click();
  assert.deepEqual(await selection(page.locator('.workspace-switcher-dropdown .ant-dropdown-menu-item-selected')), current);
  await page.keyboard.press('Escape');
  await button('收起侧栏').click();
  await button('展开侧栏').waitFor();
  await checkViewport(page, 1024, 72);
  await checkViewport(page, 390, 0);
  await button('打开导航').click();
  assert.deepEqual(await selection(page.locator('.mobile-navigation .ant-menu-item-selected')), current);
  await page.keyboard.press('Escape');
  await page.locator('.mobile-navigation').waitFor({ state: 'hidden' });
  await button('打开系统设置').click();
  assert.deepEqual(await selection(page.locator('.platform-settings-categories .is-active')), current);
  await button('返回工作台').click();
  await page.locator('.preview-heading').waitFor();
  await checkViewport(page, 1440, 72);
  assert.deepEqual(errors, []);
  console.log('Workspace palette, headings and desktop/mobile navigation passed.');
} finally {
  await browser.close();
}
