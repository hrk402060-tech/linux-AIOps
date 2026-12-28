import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const output = process.env.VISUAL_OUTPUT || '/tmp/sentinel-login-responsive';
await mkdir(output, { recursive: true });
const browser = await chromium.launch({ headless: true, executablePath: process.env.CHROMIUM_PATH });
const sizes = [
  ['wide', 2560, 1440], ['capture', 2543, 1246], ['scaled', 2260, 1108],
  ['desktop', 1920, 1080], ['zoom110', 1745, 900], ['edge', 1600, 900],
  ['laptop', 1440, 900], ['short', 1366, 768], ['compact', 1280, 720],
  ['zoom150', 1280, 640], ['tablet-landscape', 1024, 768],
  ['tablet', 768, 1024], ['mobile', 390, 844], ['small', 320, 568],
  ['keyboard', 390, 420], ['landscape', 844, 390],
  ['wide-short', 1920, 768], ['ultrawide-short', 2560, 720],
  ['break1000', 1000, 800], ['break1001', 1001, 801],
  ['break600', 600, 800], ['break601', 601, 801],
  ['break1250', 1250, 800], ['break1251', 1251, 801],
];

/** Sample the visible Three.js model, not just the canvas element's dimensions. */
async function modelBounds(page) {
  return page.locator('.pl-scene-canvas').evaluate((canvas) => {
    const sample = document.createElement('canvas');
    sample.width = canvas.clientWidth;
    sample.height = canvas.clientHeight;
    const context = sample.getContext('2d');
    context.drawImage(canvas, 0, 0, sample.width, sample.height);
    const pixels = context.getImageData(0, 0, sample.width, sample.height).data;
    const stage = canvas.getBoundingClientRect();
    const label = canvas.closest('.pl-scene').querySelector('.pl-core-label').getBoundingClientRect();
    const centerX = label.left + label.width / 2 - stage.left;
    const centerY = label.top + label.height / 2 - stage.top;
    let white = 0, coreBlue = 0;
    let left = sample.width, right = 0, top = sample.height, bottom = 0, count = 0;
    for (let i = 3; i < pixels.length; i += 4) {
      if (pixels[i] < 190) continue;
      const x = (i >> 2) % sample.width, y = Math.floor((i >> 2) / sample.width);
      left = Math.min(left, x);
      right = Math.max(right, x);
      top = Math.min(top, y);
      bottom = Math.max(bottom, y);
      const r = pixels[i - 3], g = pixels[i - 2], b = pixels[i - 1];
      if (Math.min(r, g, b) >= 245) white++;
      if (Math.abs(x - centerX) < sample.height * 0.21 && Math.abs(y - centerY) < sample.height * 0.17
          && b > 140 && b - r > 85 && b - g > 35) coreBlue++;
      count++;
    }
    return { left, right, top, bottom, count, white, coreBlue };
  });
}

/** Test the built bundle offline by default. Never submit a real login. */
async function openLogin(page) {
  const url = process.env.APP_URL || 'http://login.test/';
  const dist = new URL('../frontend/dist/', import.meta.url);
  await page.route('**/*', (route) => {
    const request = route.request();
    const { pathname, origin } = new URL(request.url());
    if (request.method() !== 'GET' || origin !== new URL(url).origin) return route.abort();
    if (process.env.APP_URL) return route.continue();
    if (pathname === '/api/v1/auth/identity/options') return route.fulfill({
      json: { local_login_enabled: true, ldap_enabled: false, oidc_enabled: false },
    });
    if (pathname.startsWith('/api/')) return route.fulfill({ status: 401, json: {} });
    if (pathname !== '/' && !/^\/assets\/[\w.-]+$/.test(pathname)) return route.abort();
    return route.fulfill({ path: fileURLToPath(new URL(pathname === '/' ? 'index.html' : pathname.slice(1), dist)) });
  });
  await page.goto(url, { waitUntil: 'networkidle' });
  await page.locator('.pl-auth input[autocomplete=username]').waitFor();
}

/** @param {import('playwright').Page} page */
async function geometry(page) {
  return page.evaluate(() => {
    const rect = (selector) => document.querySelector(selector).getBoundingClientRect();
    const panel = rect('.pl-auth'), intro = rect('.pl-identity'), stage = rect('.pl-scene');
    const form = rect('.pl-auth form'), button = rect('.pl-submit');
    const w = document.documentElement.clientWidth;
    const labels = [...document.querySelectorAll('.pl-scene-label, .pl-core-label')].map((el) => el.getBoundingClientRect());
    const separate = labels.every((a, i) => labels.slice(i + 1).every((b) =>
      a.right <= b.left || b.right <= a.left || a.bottom <= b.top || b.bottom <= a.top));
    return {
      left: Math.round(intro.left), right: Math.round(w - panel.right), card: Math.round(panel.width),
      stage: [Math.round(stage.width), Math.round(stage.height)],
      overflow: document.documentElement.scrollWidth - w, scroll: document.documentElement.scrollHeight - innerHeight,
      formInside: form.left >= panel.left && form.right <= panel.right,
      separate: stage.width ? separate && stage.right <= panel.left && intro.bottom <= stage.top : intro.bottom <= panel.top,
      buttonVisible: button.top >= 0 && button.bottom <= innerHeight,
    };
  });
}

/** @param {import('playwright').Page} page */
async function afterRender(page) {
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
}

/**
 * Verify the projected center stays readable and the scene remains interactive.
 * @param {import('playwright').Page} page
 * @param {string} name
 * @param {Awaited<ReturnType<typeof geometry>>} info
 */
async function checkScene(page, name, info) {
  const canvas = page.locator('.pl-scene-canvas');
  const box = await modelBounds(page);
  console.log(name, 'model', box);
  assert.ok(box.count > 10000 && box.left > 0 && box.right < info.stage[0] - 1
    && box.top > 0 && box.bottom < info.stage[1] - 1, name + ': canvas blank or clipped');
  assert.ok(box.white < box.count * 0.3, name + ': overexposed platform');
  assert.ok(box.coreBlue > box.count * 0.09, name + ': central hub lacks contrast');
  if (info.stage[0] > 1200) assert.ok(box.right - box.left >= 380, name + ': model too small');
  await page.locator('.pl-scene').screenshot({ path: output + '/' + name + '-scene.png' });
  const previous = await page.locator('.pl-label-assets').evaluate(node => node.style.left);
  await canvas.press('ArrowLeft');
  await page.waitForFunction((x) => document.querySelector('.pl-label-assets').style.left !== x,
    previous, { timeout: 3000 });
  assert.notDeepEqual(await modelBounds(page), box, name + ': rotation');
  await canvas.press('Home');
  if (name !== 'desktop') return;
  await afterRender(page);
  const stage = await canvas.boundingBox();
  const x = stage.x + stage.width * 0.12, y = stage.y + stage.height * 0.5;
  await page.mouse.move(x, y);
  await page.mouse.down();
  await page.mouse.move(x + 85, y, { steps: 5 });
  await page.mouse.up();
  await afterRender(page);
  const rotated = await modelBounds(page);
  assert.notDeepEqual(rotated, box, 'drag must rotate the scene');
  await canvas.press('-');
  await afterRender(page);
  const smaller = await modelBounds(page);
  assert.ok(smaller.count < rotated.count, 'zoom out');
  await page.mouse.wheel(0, -100);
  await afterRender(page);
  assert.ok((await modelBounds(page)).count > smaller.count, 'zoom in with mouse wheel');
  for (const label of await page.locator('.pl-scene-label').all()) {
    await label.click();
    assert.equal(await label.getAttribute('aria-pressed'), 'true');
    assert.ok((await geometry(page)).separate, 'overlap after choosing a domain');
  }
  await page.mouse.dblclick(x, y);
  await page.waitForFunction(() => !document.querySelector('.pl-scene-label[aria-pressed=true]'));
  await afterRender(page);
  assert.ok(Math.abs((await modelBounds(page)).count - box.count) < box.count * 0.015, 'reset framing');
}

try {
  const page = await browser.newPage({ reducedMotion: 'reduce' });
  const errors = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await openLogin(page);
  for (const [name, width, height] of sizes) {
    await page.setViewportSize({ width, height });
    await page.evaluate(() => window.scrollTo(0, 0));
    if (width > 900) await page.locator('.pl-scene[data-ready=true]').waitFor({ timeout: 10000 });
    await afterRender(page);
    const info = await geometry(page);
    console.log(name, JSON.stringify(info));
    assert.equal(info.overflow, 0, name + ': horizontal overflow');
    assert.ok(info.formInside && info.separate, name + ': overlapping content');
    if (width >= 1600) {
      assert.equal(info.card, 460, name + ': card width');
      assert.ok(Math.abs(info.left - info.right) <= 1 && info.left < width * 0.12, name + ': wide gutters');
      if (height >= 900) assert.equal(info.scroll, 0, name + ': unnecessary vertical scroll');
    }
    if (height >= 760) assert.ok(info.buttonVisible, name + ': login below fold');
    if (width <= 900) assert.equal(info.stage[0], 0, name + ': scene hidden on mobile');
    await page.screenshot({ path: output + '/' + name + '.png', fullPage: true });
    if (['capture', 'scaled', 'desktop', 'laptop'].includes(name)) {
      await checkScene(page, name, info);
    }
  }
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
