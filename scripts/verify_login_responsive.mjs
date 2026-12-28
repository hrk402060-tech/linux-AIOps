import assert from 'node:assert/strict';
import { openLogin, startLoginBrowser } from './login_browser.mjs';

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
  ['break1100', 1100, 800], ['break1101', 1101, 801],
  ['narrow-desktop', 1279, 800], ['standard', 1536, 864], ['large', 1680, 1050],
  ['break900', 900, 768], ['break901', 901, 768], ['phone', 390, 844],
  ['restored', 1920, 1080],
];

/** @param {import('playwright').Page} page */
async function geometry(page) {
  return page.evaluate(() => {
    const rect = (selector) => document.querySelector(selector).getBoundingClientRect();
    const panel = rect('.pl-auth'), intro = rect('.pl-identity'), main = rect('.pl-main');
    const form = rect('.pl-auth form'), button = rect('.pl-submit');
    const w = document.documentElement.clientWidth;
    const style = getComputedStyle(document.querySelector('.pl-main'));
    const brandLeft = rect('.pl-brand').left;
    const copyAligned = [...document.querySelectorAll('.pl-identity h1 span, .pl-intro')].every(node => {
      const range = document.createRange();
      range.selectNodeContents(node);
      const text = range.getBoundingClientRect();
      const offset = w <= 900 ? text.left + text.width / 2 - w / 2 : text.left - brandLeft;
      return text.width > 0 && Math.abs(offset) < 2;
    });
    return {
      copyAligned: copyAligned && (w <= 900 || Math.abs(rect('.pl-highlights').left - brandLeft) < 2),
      copyLeft: Math.round(intro.left), card: Math.round(panel.width),
      formAtRight: Math.abs(main.right - parseFloat(style.paddingRight) - panel.right) < 1,
      aligned: Math.abs(intro.top + intro.height / 2 - panel.top - panel.height / 2) < 2,
      separate: w <= 900 ? intro.bottom <= panel.top : intro.right <= panel.left,
      overflow: document.documentElement.scrollWidth - w, scroll: document.documentElement.scrollHeight - innerHeight,
      formInside: form.left >= panel.left && form.right <= panel.right && panel.right <= w,
      buttonVisible: button.top >= 0 && button.bottom <= innerHeight,
      scene: !!document.querySelector('.pl-main canvas, .pl-scene, .pl-architecture, .login-companion'),
    };
  });
}

const { browser, output } = await startLoginBrowser('/tmp/sentinel-login-responsive');
try {
  const page = await browser.newPage({ reducedMotion: 'reduce', viewport: { width: 390, height: 844 } });
  const errors = [];
  page.on('pageerror', (error) => errors.push(error.message));
  page.on('request', request => {
    if (/\/(loginPlatformRenderer|three)[-.]/i.test(request.url())) errors.push(request.url());
  });
  await openLogin(page, process.env.APP_URL);
  for (const [name, width, height] of sizes) {
    await page.setViewportSize({ width, height });
    await page.evaluate(() => window.scrollTo(0, 0));
    const info = await geometry(page);
    console.log(name, JSON.stringify(info));
    assert.equal(info.scene, false, name + ': unexpected scene or placeholder');
    assert.equal(info.overflow, 0, name + ': horizontal overflow');
    assert.ok(info.copyAligned && (width <= 900 || info.aligned), name + ': misaligned login copy');
    if (width > 900) assert.ok(info.formAtRight, name + ': login form moved');
    assert.ok(info.formInside && info.separate, name + ': overlapping content');
    if (width >= 1280 && height >= 720) assert.equal(info.scroll, 0, name + ': unnecessary vertical scroll');
    if (width >= 1280) assert.equal(info.card, 460, name + ': card width');
    if (height >= 760) assert.ok(info.buttonVisible, name + ': login below fold');
    await page.screenshot({ path: output + '/' + name + '.png', fullPage: true });
  }
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
