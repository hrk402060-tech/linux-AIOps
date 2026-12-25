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
    const { color, backgroundColor, backgroundImage } = getComputedStyle(element);
    return { color, backgroundColor, backgroundImage };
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
  assert.deepEqual(layout, { left: offset, overflow: 0, size: width <= 600 ? '24px' : '28px', line: width <= 600 ? '32px' : '36px' });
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
  assert.deepEqual(current, {
    color: 'rgb(255, 255, 255)',
    backgroundColor: 'rgba(0, 0, 0, 0)',
    backgroundImage: 'linear-gradient(100deg, rgba(55, 205, 157, 0.32), rgba(55, 205, 157, 0.1))',
  });
  await checkViewport(page, 1440, 232);
  const header = await selection(page.locator('.topbar'));
  assert.equal(header.backgroundColor, 'rgba(255, 255, 255, 0.87)');
  assert.equal(header.color, 'rgb(48, 68, 59)');
  const rail = await selection(page.locator('.desktop-sider .ant-layout-sider-children'));
  assert.match(rail.backgroundImage, /linear-gradient\(rgb\(13, 47, 38\)/);
  assert.equal((await page.locator('.brand').boundingBox()).height, (await page.locator('.topbar').boundingBox()).height);
  await button('切换工作台').click();
  assert.deepEqual(await selection(page.locator('.workspace-switcher-dropdown .ant-dropdown-menu-item-selected')), {
    color: 'rgb(14, 122, 90)',
    backgroundColor: 'rgb(230, 244, 237)',
    backgroundImage: 'none',
  });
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
  assert.deepEqual(await selection(page.locator('.platform-settings-categories .is-active')), {
    color: 'rgb(11, 106, 80)',
    backgroundColor: 'rgba(0, 0, 0, 0)',
    backgroundImage: 'linear-gradient(100deg, rgb(229, 244, 237), rgb(242, 250, 246))',
  });
  await button('返回工作台').click();
  await page.locator('.preview-heading').waitFor();
  await checkViewport(page, 1440, 72);
  assert.deepEqual(errors, []);
  console.log('Workspace palette, headings and desktop/mobile navigation passed.');
} finally {
  await browser.close();
}
