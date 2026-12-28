import assert from 'node:assert/strict';
import { openLogin, startLoginBrowser } from './login_browser.mjs';

/** Exercise feedback against intercepted local requests only.
 * @param {import('playwright').Page} page
 * @param {string} prefix
 */
async function checkForm(page, prefix) {
  await openLogin(page);
  const user = page.getByLabel('用户名', { exact: true });
  const password = page.getByLabel('密码', { exact: true });
  const button = page.locator('.pl-submit');
  await page.getByRole('button', { name: '登录帮助' }).focus();
  await page.keyboard.press('Tab');
  assert.ok(await user.evaluate(node => node === document.activeElement));
  await user.fill('visual-check');
  await password.fill('offline-only');
  assert.equal(await password.getAttribute('type'), 'password');
  let respond;
  const pending = new Promise(resolve => { respond = resolve; });
  await page.route('**/api/v1/auth/login', async route => {
    await pending;
    await route.fulfill({ status: 401, json: { detail: '登录失败' } });
  }, { times: 1 });
  await button.click();
  await page.getByText('正在验证账号，请稍候').waitFor();
  assert.ok(await button.isDisabled());
  respond();
  await page.getByRole('alert').filter({ hasText: '登录失败' }).waitFor();
  assert.equal(await user.inputValue(), 'visual-check');
  assert.ok(await button.isEnabled());
  await page.screenshot({ path: `${prefix}-failure.png`, fullPage: true });
  await page.route('**/api/v1/auth/login', route => route.fulfill({ json: {
    id: 'visual-only', username: 'visual-check', display_name: 'Visual', role: 'auditor',
    enabled: true, must_change_password: false, created_at: '2026-09-16T00:00:00Z', last_login_at: null,
  } }));
  await button.click();
  await page.getByText('验证成功，正在进入工作台').waitFor();
  assert.ok(await button.isDisabled());
  await page.screenshot({ path: `${prefix}-success.png`, fullPage: true });
}

const { browser, output } = await startLoginBrowser('/tmp/sentinel-login-visual');
try {
  for (const [name, width, height] of [['desktop', 1440, 900], ['mobile', 390, 844], ['mobile-small', 320, 740]]) {
    const page = await browser.newPage({ viewport: { width, height }, reducedMotion: 'reduce' });
    const errors = [];
    page.on('pageerror', (error) => errors.push(error.message));
    await checkForm(page, `${output}/${name}`);
    assert.deepEqual(errors, []);
    await page.close();
    console.log(`${name}: keyboard focus, loading, failure, retry and success passed`);
  }
} finally {
  await browser.close();
}
